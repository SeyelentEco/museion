"""Starting, stopping and fitting the helpers from the window: the content
server, the reranker and the chat model.

Progress goes out as "service-progress" events so the page can say what it
is waiting for -- a large model can take minutes, and silence during that
looks like a hang.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path

from museion import catalog, fit, hardware
from museion.appstate import AppState, UiError, file_name, local
from museion.config import Config
from museion.sidecar import CHAT, KIWIX, RERANKER, kiwix_args, llama_args

KIWIX_HEALTH = "/catalog/v2/entries"
LLAMA_HEALTH = "/v1/models"

# The reranker's settings. A cross-encoder reads the question and a passage
# together, so the batch must hold both whole. 4096 of context is room for
# four passages at once; 8192 cost half a gigabyte more of the graphics card
# and ranked no faster.
RERANKER_ARGS = ["--reranking", "--pooling", "rank", "--batch-size", "2048",
                 "--ubatch-size", "2048", "--ctx-size", "4096"]

# Layers of the reranker on the graphics card when it shares one with the
# chat model: all of them.
RERANKER_GPU_LAYERS = 99

# Flags the chat model always runs with, on top of its own: tool calling
# needs the model's own chat template (--jinja), and the KV cache is q8_0
# because harsher quantisation degrades tool calling. Two slots: the
# conversation's, and one for the search rewrite so it does not push the
# conversation's cached prompt out (llama.Llama.side); the context is one
# pool both draw on (--kv-unified), so each still gets all of it -- without
# it each slot got half. With one pool the server also empties a slot that
# sits idle when the other starts work, unless told not to
# (--no-cache-idle-slots): the rewrite emptied the conversation's slot, and
# the second slot saved nothing.
CHAT_FLAGS = ["--flash-attn", "on", "--jinja", "--parallel", "2", "--kv-unified", "--no-cache-idle-slots",
              "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]


def service_state(state: AppState) -> dict:
    """Just the service flags, for the header dots. Cheap enough to poll: it
    touches the supervisor's process list and nothing else."""
    s = state.supervisor
    return {
        "kiwix_running": s.is_running(KIWIX),
        "chat_running": s.is_running(CHAT),
        "reranker_running": s.is_running(RERANKER),
    }


def start_services(state: AppState) -> None:
    """Bring up the helpers, reporting each step.

    A server already answering on the port is used, not replaced. That is
    what makes a restart of the app cost seconds when the servers were left
    up (MUSEION_KEEP_SERVICES=1 while developing), and it also means two
    copies of Museion do not fight over one GPU."""
    cfg = state.config()
    if not cfg.kiwix_exe:
        raise UiError("kiwix-serve path not configured")
    if not cfg.llama_exe:
        raise UiError("llama-server path not configured")
    if not cfg.library_dir:
        raise UiError("no library configured")

    def say(message: str) -> None:
        state.emit("service-progress", message)

    sup = state.supervisor
    kiwix_health = local(cfg.kiwix_port) + KIWIX_HEALTH
    # A helper started over other settings -- the library moved to a bigger
    # disk, another reranker chosen -- is restarted, not kept as it was.
    started = sup.started_with(KIWIX)
    if started and started != kiwix_args(cfg.kiwix_exe, cfg.content_dirs(), cfg.kiwix_port):
        sup.stop(KIWIX)
    if sup.adopt(KIWIX, cfg.kiwix_port, kiwix_health):
        say("Content server already running; using it.")
    else:
        say("Starting the content server…")
        sup.start_kiwix(cfg.kiwix_exe, cfg.content_dirs(), cfg.kiwix_port)
        sup.wait_ready(KIWIX, kiwix_health, 60)

    if not cfg.chat_model:
        raise UiError("no chat model configured")
    # The fit first: it starts the reranker where it will run, on the card,
    # so the split leaves room for it (measure_fit).
    fit_if_due(state, cfg, say)
    start_reranker(state, cfg, reranker_layers(cfg), say)
    say("Loading the chat model — this can take a few minutes…")
    start_chat(state, cfg, cfg.chat_model, cfg.chat_args, cfg.chat_gpu_layers)
    say("Ready.")


def reranker_layers(cfg: Config) -> int:
    """Where the reranker runs: on the graphics card beside a chat model
    whose split was measured with it there, on the CPU otherwise.

    It used to run on the CPU so as not to take the card from the chat
    model. On the 3060 that cost a fifth of every answer: 19 passages a
    second, about a hundred per question. On the card it ranks 46 a second
    for about 1 GB, and the split measured around it moves two or three
    blocks' experts to the CPU; a benchmark run came out 12% faster for it.
    A split measured since has the bigger prompt step in its arguments
    (fit.UBATCH), and only such a split was measured with the reranker on
    the card: beside an older one, or a model never measured, it would push
    the chat model out of the card's memory, and that is five times slower."""
    return RERANKER_GPU_LAYERS if cfg.chat_gpu_layers != 0 and "-ub" in cfg.chat_args else 0


def start_reranker(state: AppState, cfg: Config, layers: int, say: Callable[[str], None]) -> None:
    """Bring up the reranker with `layers` on the graphics card, restarting
    one of ours that runs with others. Not starting is said, not raised:
    the reranker sharpens answers, it is not needed for one, and failing
    here kept the chat model from starting at all."""
    sup = state.supervisor
    health = local(cfg.reranker_port) + LLAMA_HEALTH
    started = sup.started_with(RERANKER)
    if started and (not cfg.reranker_model or
                    started != llama_args(cfg.llama_exe, cfg.reranker_model, cfg.reranker_port, layers, RERANKER_ARGS)):
        sup.stop(RERANKER)
        time.sleep(1)
    if not cfg.reranker_model:
        return
    if sup.adopt(RERANKER, cfg.reranker_port, health, cfg.reranker_model):
        say("Reranker already running; using it.")
        return
    say("Starting the reranker…")
    try:
        sup.start_llama(RERANKER, cfg.llama_exe, cfg.reranker_model, cfg.reranker_port, layers, RERANKER_ARGS)
        sup.wait_ready(RERANKER, health, 180)
    except (RuntimeError, OSError) as e:
        sup.stop(RERANKER)
        say(f"The reranker did not start ({e}). Answering without it.")


def fit_if_due(state: AppState, cfg: Config, say: Callable[[str], None]) -> None:
    """From a drive, on a computer with a GPU it has not been measured on, or
    with a chat model chosen since the last measurement: measure the split
    now, before it loads, and keep the result in `cfg` and this computer's
    profile. A failed measurement is said and the defaults are used; it is
    tried again next time. A split measured before Museion read prompts in
    bigger steps (fit.UBATCH) is measured again, on a drive or not: it was
    sized for the smaller step and keeps it until then."""
    stale = "-ot" in cfg.chat_args and "-ub" not in cfg.chat_args
    if not ((state.fit_due() or stale) and cfg.chat_gpu_layers != 0):
        return
    say("Measuring the chat model against this computer's GPU (first run, a new model, or a new Museion)…")
    try:
        args, layers, message = measure_fit(state, cfg)
        cfg.chat_args = args
        if layers is not None:
            cfg.chat_gpu_layers = layers
        state.save_config(cfg)
        state.mark_fitted()
        say(f"Fitted: {message}")
    except (OSError, RuntimeError, ValueError, UiError) as e:
        say(f"Could not measure the fit ({e}); starting with the defaults.")


def start_chat(state: AppState, cfg: Config, model: Path, extra: list[str], gpu_layers: int) -> None:
    """Start the chat model with Museion's own flags on top of the given
    ones, and wait for it."""
    if not cfg.llama_exe:
        raise UiError("llama-server path not configured")
    health = local(cfg.chat_port) + LLAMA_HEALTH
    sup = state.supervisor
    flags = [*extra, *CHAT_FLAGS]
    started = sup.started_with(CHAT)
    if started and started != llama_args(cfg.llama_exe, model, cfg.chat_port, gpu_layers, flags):
        # Settings chose another model, or its arguments changed, since this
        # one was started. Start services used to say "Ready." with the old
        # model still loaded, until Stop and then Start were pressed.
        sup.stop(CHAT)
        time.sleep(2)
    if not sup.adopt(CHAT, cfg.chat_port, health, model):
        sup.start_llama(CHAT, cfg.llama_exe, model, cfg.chat_port, gpu_layers, flags)
    # Waited for even when already running: one still loading after an
    # earlier Start timed out (a big model from a slow USB stick) was
    # otherwise announced as ready at once.
    sup.wait_ready(CHAT, health, 600)


def new_chat_model(cfg: Config, hw: hardware.Hardware) -> None:
    """A different chat model was chosen: give it its own arguments. The old
    model's were kept once, and its fitted split -- a layer count measured
    for its size, an -ot naming its tensors -- ran the 35B as if it were the
    4B, spilling out of the card. A catalogue model gets the catalogue's
    arguments; any other keeps what the person added, without the split."""
    if not cfg.chat_model:
        return
    known = next((m for m in catalog.models() if m.filename == cfg.chat_model.name), None)
    if known is not None:
        cfg.chat_args = list(known.server_args)
    else:
        cfg.chat_args = without_layers(cfg.chat_args, ("-ngl", "--n-gpu-layers", "-ot", "--override-tensor"))
    cfg.chat_gpu_layers = 0 if hw.accelerator.kind == hardware.CPU else 999


def stop_services(state: AppState) -> None:
    state.supervisor.stop_all()


def restart_kiwix(state: AppState, cfg: Config, wait: bool = True) -> None:
    """kiwix-serve only knows the files it was started with, so new or
    removed content means starting it again."""
    if not cfg.kiwix_exe:
        raise UiError("kiwix-serve path not configured")
    state.supervisor.stop(KIWIX)
    state.supervisor.start_kiwix(cfg.kiwix_exe, cfg.content_dirs(), cfg.kiwix_port)
    if wait:
        state.supervisor.wait_ready(KIWIX, local(cfg.kiwix_port) + KIWIX_HEALTH, 60)


def swap_chat_model(state: AppState, cfg: Config, candidate: Path) -> None:
    """Swap the running chat model for another -- fitted to the GPU first --
    for the duration of a benchmark."""

    def say(message: str) -> None:
        state.emit("service-progress", message)

    exe = fit_exe(cfg)
    say("Stopping the current chat model…")
    state.supervisor.stop(CHAT)
    time.sleep(2)

    # Fit the candidate the way set-up fits the configured model. A dense
    # model that fits entirely gets every layer; a MoE gets its split.
    say(f"Fitting {file_name(candidate)} to this GPU…")
    try:
        result = fit.fit_model(exe, candidate, fit.CONTEXT)
        args, layers = without_layers(result.args), result.gpu_layers if result.gpu_layers is not None else 999
    except (OSError, RuntimeError, ValueError) as e:
        say(f"Fit failed ({e}); trying with everything on the GPU.")
        args, layers = ["--ctx-size", "16384"], 999

    say(f"Loading {file_name(candidate)}…")
    start_chat(state, cfg, candidate, args, layers)


def restore_chat_model(state: AppState, cfg: Config) -> None:
    """Put the configured chat model back after a benchmark, whatever
    happened during it."""
    state.emit("service-progress", "Restoring the configured chat model…")
    state.supervisor.stop(CHAT)
    time.sleep(2)
    if not cfg.chat_model:
        return
    try:
        start_chat(state, cfg, cfg.chat_model, cfg.chat_args, cfg.chat_gpu_layers)
        state.emit("service-progress", "Ready.")
    except (OSError, RuntimeError, UiError) as e:
        state.emit("service-progress", f"Could not restore the chat model: {e}")


def fit_chat_model(state: AppState) -> str:
    """Measure the chat model against this machine and store the offload
    split. Returns a sentence for the person."""
    cfg = state.config()
    args, gpu_layers, message = measure_fit(state, cfg)
    cfg.chat_args = args
    if gpu_layers is not None:
        cfg.chat_gpu_layers = gpu_layers
    state.save_config(cfg)
    state.mark_fitted()
    return message


def measure_fit(state: AppState, cfg: Config) -> tuple[list[str], int | None, str]:
    """Run llama-fit-params for the configured model and return the chat
    arguments to use, the GPU layer count, and a sentence for the person."""
    if not cfg.chat_model:
        raise UiError("no chat model configured")
    exe = fit_exe(cfg)

    # The model answers with the configured context, but `edit` runs it at
    # fit.CONTEXT without measuring again, so the split is measured for the
    # larger of the two: fitted at 16k and run at 32k for opencode, the 35B
    # filled the card. The configured context is kept for answering.
    ctx = None
    for flag, value in zip(cfg.chat_args, cfg.chat_args[1:]):
        if flag in ("--ctx-size", "-c") and value.isdigit():
            ctx = int(value)
            break
    ctx = ctx or fit.CONTEXT

    # The fit measures free GPU memory. With the chat model already resident
    # the card reads as nearly full and the split comes out far too cautious:
    # measured on the development machine, blocks 10-40 offloaded instead of
    # 15-40. So the model is stopped first, and the person is told to start
    # services again.
    if state.supervisor.is_running(CHAT):
        state.supervisor.stop(CHAT)
        time.sleep(2)
    # And the reranker is put where it runs beside a measured split, on the
    # card (reranker_layers), so the split leaves room for it. Measured
    # without it there -- set-up fits before anything is started -- the
    # split took the reranker's gigabyte too.
    if cfg.chat_gpu_layers != 0:
        start_reranker(state, cfg, RERANKER_GPU_LAYERS, lambda message: None)
    result = fit.fit_model(exe, cfg.chat_model, max(ctx, fit.CONTEXT))

    # Keep any arguments the person added, replace the fitted ones. The fit's
    # own -c is the measuring context, so the configured one is put back.
    args = ["-c", str(ctx)]
    skip = False
    for a in cfg.chat_args:
        if skip:
            skip = False
            continue
        if a in ("--ctx-size", "-c", "-ngl", "--n-gpu-layers", "-ot", "-ub", "--ubatch-size"):
            skip = True
            continue
        args.append(a)
    args += without_layers(result.args, ("-ngl", "--n-gpu-layers", "-c", "--ctx-size"))

    layers = "all" if result.gpu_layers is None else str(result.gpu_layers)
    where = ("expert tensors split between GPU and CPU." if "-ot" in result.args
             else "everything resident on the GPU.")
    return args, result.gpu_layers, f"{layers} layers on the GPU; {where}"


def without_layers(args: list[str], flags: tuple[str, ...] = ("-ngl", "--n-gpu-layers")) -> list[str]:
    """The arguments without -ngl and its value: the supervisor passes the
    layer count itself, from chat_gpu_layers. Other flags (with values) can
    be named to drop as well."""
    out = []
    i = 0
    while i < len(args):
        if args[i] in flags:
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


def fit_exe(cfg: Config) -> Path:
    """llama-fit-params, which comes in the same llama.cpp build as
    llama-server and sits beside it."""
    if not cfg.llama_exe:
        raise UiError("llama-server path not configured")
    return cfg.llama_exe.parent / ("llama-fit-params.exe" if sys.platform == "win32" else "llama-fit-params")

