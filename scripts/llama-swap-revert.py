#!/usr/bin/env python3
"""Reload the main model when llama-swap's /running reports an empty list."""

from http.client import HTTPException
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import quote, urlsplit
from urllib.request import urlopen


def settings():
    names = ("MAIN_MODEL", "SWAP", "OUT")
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        raise SystemExit("Missing required setting(s): " + ", ".join(missing))
    model, swap, out = (os.environ[name] for name in names)
    url = urlsplit(swap)
    if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
        raise SystemExit("SWAP must be an HTTP(S) base URL without a query or fragment")
    return model, swap.rstrip("/"), Path(out).expanduser()


def running_models(swap):
    with urlopen(f"{swap}/running", timeout=10) as response:
        payload = json.load(response)
    running = payload.get("running") if isinstance(payload, dict) else None
    if not isinstance(running, list) or any(
        not isinstance(entry, dict)
        or not isinstance(entry.get("model"), str)
        or not isinstance(entry.get("state"), str)
        for entry in running
    ):
        raise ValueError("expected a running model list from /running")
    return {entry["model"]: entry["state"] for entry in running}


def atomic_write(path, data, mode):
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(f.name)
    try:
        with f:
            f.write(data)
            os.fchmod(f.fileno(), mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def model_label(value):
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def main():
    model, swap, out = settings()
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    state_path = state_dir / "llama-swap-revert.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {"reverts": 0, "failures": 0, "last_revert": 0, "last_failure": 0}

    router_up, main_loaded, other = 1, 0, ""
    try:
        running = running_models(swap)
    except (OSError, ValueError, HTTPException) as error:
        router_up = 0
        print(f"llama-swap /running check failed: {error}")
    else:
        main_loaded = int(running.get(model) == "ready")
        other = ",".join(name for name in running if name != model)
        if not running:
            # v271 queues this request if a concurrent swap would evict a busy backend.
            try:
                with urlopen(f"{swap}/upstream/{quote(model, safe='')}/health", timeout=300):
                    pass
            except (OSError, HTTPException) as error:
                state["failures"] += 1
                state["last_failure"] = int(time.time())
                print(f"Could not load the main model: {error}")
            else:
                state["reverts"] += 1
                state["last_revert"] = int(time.time())
                main_loaded = 1
                print(f"Loaded the main model ({model})")

    state_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(state_path, json.dumps(state) + "\n", 0o600)

    lines = [
        "# HELP llama_swap_revert_main_loaded Whether the main model was ready after this check.",
        "# TYPE llama_swap_revert_main_loaded gauge",
        f'llama_swap_revert_main_loaded{{model="{model_label(model)}"}} {main_loaded}',
        "# HELP llama_swap_revert_other_loaded Whether any alternate model was listed by /running.",
        "# TYPE llama_swap_revert_other_loaded gauge",
        f'llama_swap_revert_other_loaded{{other="{model_label(other)}"}} {int(bool(other))}',
        "# HELP llama_swap_revert_router_up Whether /running returned a model list.",
        "# TYPE llama_swap_revert_router_up gauge",
        f"llama_swap_revert_router_up {router_up}",
        "# HELP llama_swap_revert_reverts_total Successful main-model reloads.",
        "# TYPE llama_swap_revert_reverts_total counter",
        f"llama_swap_revert_reverts_total {state['reverts']}",
        "# HELP llama_swap_revert_failures_total Main-model reloads that failed or timed out.",
        "# TYPE llama_swap_revert_failures_total counter",
        f"llama_swap_revert_failures_total {state['failures']}",
        "# HELP llama_swap_revert_last_revert_timestamp_seconds Time of the latest successful reload.",
        "# TYPE llama_swap_revert_last_revert_timestamp_seconds gauge",
        f"llama_swap_revert_last_revert_timestamp_seconds {state['last_revert']}",
        "# HELP llama_swap_revert_last_failure_timestamp_seconds Time of the latest failed reload.",
        "# TYPE llama_swap_revert_last_failure_timestamp_seconds gauge",
        f"llama_swap_revert_last_failure_timestamp_seconds {state.get('last_failure', 0)}",
        "# HELP llama_swap_revert_last_run_timestamp_seconds Time the latest check finished.",
        "# TYPE llama_swap_revert_last_run_timestamp_seconds gauge",
        f"llama_swap_revert_last_run_timestamp_seconds {int(time.time())}",
    ]
    atomic_write(out, "\n".join(lines) + "\n", 0o644)


if __name__ == "__main__":
    main()
