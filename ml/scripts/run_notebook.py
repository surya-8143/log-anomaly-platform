"""Run a notebook from top to bottom and save it with its outputs (``task ml:eda``).

Usage: uv run python ml/scripts/run_notebook.py ml/notebooks/01-hdfs-eda.ipynb

The notebook runs in its own folder, as in VS Code. No timing metadata is
stored, so the file only changes when an output does, and it is written with LF
line endings like every other text file in the repo.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import nbformat
from nbclient import NotebookClient

from logad.files import write_text


def run_notebook(path: Path, timeout: int = 600) -> None:
    if sys.platform == "win32":
        # The kernel's messaging library (zmq) needs the selector event loop; Windows
        # defaults to the proactor loop and prints a warning on every run.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    notebook = nbformat.read(path, as_version=4)
    client = NotebookClient(
        notebook,
        timeout=timeout,
        kernel_name="python3",
        record_timing=False,
        resources={"metadata": {"path": str(path.parent)}},
    )
    client.execute()
    write_text(path, nbformat.writes(notebook).rstrip("\n") + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("notebook", type=Path)
    parser.add_argument("--timeout", type=int, default=600, help="seconds per cell")
    args = parser.parse_args()
    run_notebook(args.notebook, args.timeout)
    print(f"ran {args.notebook}")


if __name__ == "__main__":
    main()
