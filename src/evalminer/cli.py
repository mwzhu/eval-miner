"""Command line. Exit codes: 0 done, 75 model asks pending, 4 done but a model ask failed, 3 nothing admitted, 2 bad spec or usage, 1 error."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

from evalminer.run import UsageError, run
from evalminer.spec import SpecError

EXIT_DONE, EXIT_ERROR, EXIT_USAGE, EXIT_NOTHING, EXIT_FAILED_ASKS, EXIT_PENDING = 0, 1, 2, 3, 4, 75
STATUS_EXIT = {"done": EXIT_DONE, "pending": EXIT_PENDING, "nothing_admitted": EXIT_NOTHING}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evalminer", description="Mine an eval set from workflow history.")
    commands = parser.add_subparsers(dest="command", required=True)

    mine = commands.add_parser("run", help="mine a spec into an eval set")
    mine.add_argument("spec", type=Path, help="workflow spec YAML")
    mine.add_argument("--run-dir", type=Path, required=True, help="where the run keeps its state and output")
    mine.add_argument("--llm", choices=["batch", "exec"], default="batch")
    mine.add_argument("--llm-cmd", help="command for --llm exec: request JSON on stdin, reply JSON on stdout")
    mine.add_argument("--cache", type=Path, help="shared cache dir (default ~/.cache/evalminer)")
    mine.add_argument("--limit", type=int, help="mine only the first N frozen episodes")

    compare = commands.add_parser("compare", help="compare a run with a hand-built set")
    compare.add_argument("run_dir", type=Path, help="a finished run dir")
    compare.add_argument("--expected", type=Path, required=True, help="a hand-built set in the exporter format")

    serve = commands.add_parser("serve", help="review a finished run in the local workbench")
    serve.add_argument("--run-dir", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--reviewer", default=os.environ.get("USER", ""))
    serve.add_argument("--cache", type=Path, help="shared offline episode cache")

    studio = commands.add_parser("studio", help="write and review eval sets on any topic in the local studio")
    studio.add_argument("--home", type=Path, default=Path("~/evalstudio"), help="where the eval sets are kept")
    studio.add_argument("--port", type=int, default=8765)
    studio.add_argument("--reviewer", default=os.environ.get("USER", ""))
    studio.add_argument("--model-cmd", help="model command: request JSON on stdin, reply JSON on stdout")
    return parser


def _run(args: argparse.Namespace) -> int:
    result = run(args.spec, args.run_dir, args.llm, args.llm_cmd, args.cache, args.limit)
    shown = ", ".join(f"{status} {n}" for status, n in sorted(result.counts.items())) or "no episodes"
    print(f"{result.status}: {shown}")
    if result.pending:
        print(f"{result.pending} model asks pending. Answer them as described in {result.paths['PENDING.md']}, then run again.")
    elif "out" in result.paths:
        print(f"wrote {result.paths['out']}")
    if result.status == "done" and result.failed:
        print(
            f"{result.failed} model asks got no acceptable answer, so their episodes are missing from the set."
            f" See {result.paths['PENDING.md']}.",
            file=sys.stderr,
        )
        return EXIT_FAILED_ASKS
    return STATUS_EXIT[result.status]


def _compare(args: argparse.Namespace) -> int:
    from evalminer.compare import compare, render

    print(render(compare(args.run_dir, args.expected)))
    return EXIT_DONE


def _serve(args: argparse.Namespace) -> int:
    from evalminer.workbench.server import serve
    from evalminer.workbench.session import open_workbench

    if not 0 <= args.port <= 65535:
        raise UsageError("choose a port between 0 and 65535")
    try:
        wb = open_workbench(args.run_dir, args.reviewer, args.cache)
    except (OSError, ValueError, RuntimeError) as error:
        raise UsageError(str(error)) from error
    try:
        serve(wb, args.port)
    except KeyboardInterrupt:
        pass
    except OSError as error:
        print(f"Could not serve the workbench on 127.0.0.1:{args.port}. {error}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        wb.close()
    return EXIT_DONE


def _studio(args: argparse.Namespace) -> int:
    from evalminer.studio.project import open_studio
    from evalminer.studio.server import serve

    if not 0 <= args.port <= 65535:
        raise UsageError("choose a port between 0 and 65535")
    try:
        studio = open_studio(args.home, args.reviewer, args.model_cmd)
    except (OSError, RuntimeError) as error:
        raise UsageError(str(error)) from error
    try:
        serve(studio, args.port)
    except KeyboardInterrupt:
        pass
    except OSError as error:
        print(f"Could not serve the studio on 127.0.0.1:{args.port}. {error}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        studio.close()
    return EXIT_DONE


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return {"run": _run, "compare": _compare, "serve": _serve, "studio": _studio}[args.command](args)
    except (SpecError, UsageError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except Exception:
        traceback.print_exc()
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
