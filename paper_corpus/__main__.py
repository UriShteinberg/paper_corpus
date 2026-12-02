"""Command line:  python -m paper_corpus <command> [options]

  enumerate      list every paper of every venue, store metadata, apply the metadata rules
  books          venues with volume_files: cut whole proceedings PDFs in books/ into papers
                 (--download first tries to download the volumes)
  fetch          download + parse full text in queue order until the target is met (resumable)
  reparse        re-extract every PDF-based paper with GROBID (start GROBID first)
  grobid-trial   compare GROBID with PyMuPDF on a sample of cached PDFs; writes a report, changes nothing
  export         write the dataset/ folder (papers.jsonl, metadata.csv, text/*.md, provenance/, README.md)
  status         counts per venue/year and the most common exclusion reasons
  run            enumerate + books + fetch + export

Examples:
  python -m paper_corpus enumerate
  python -m paper_corpus fetch --target 12          # smoke test: a few papers per venue
  python -m paper_corpus grobid-trial --n 10 --venue mie
  python -m paper_corpus reparse --workers 4

Your own settings (contact_email, overrides) go in local.yaml next to config.yaml.
"""

import argparse
import logging
import sys

from . import __version__
from .config import ConfigError, email_is_placeholder, load_config
from .core import pipeline
from .core.context import Ctx
from .core.util import setup_logging
from .fulltext import volumes

COMMANDS = ["enumerate", "books", "fetch", "reparse", "grobid-trial", "export", "status", "run"]
NEEDS_EMAIL = {"enumerate", "books", "fetch", "run"}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="paper_corpus", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("--config", default="config.yaml", help="path to config.yaml (local.yaml is read next to it)")
    ap.add_argument("--target", type=int, help="fetch: override target_total (e.g. 12 for a smoke test)")
    ap.add_argument("--retry-failed", action="store_true", help="put failed papers back in the queue first")
    ap.add_argument("--download", action="store_true", help="books: try to download the volume PDFs first")
    ap.add_argument("--workers", type=int, help="reparse/grobid-trial: parallel GROBID requests")
    ap.add_argument("--n", type=int, default=10, help="grobid-trial: number of papers to compare")
    ap.add_argument("--venue", action="append", help="grobid-trial: only these venues (repeatable)")
    ap.add_argument("--version", action="version", version=f"paper_corpus {__version__}")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Config problem: {e}", file=sys.stderr)
        return 2
    if args.command in NEEDS_EMAIL and email_is_placeholder(cfg):
        print("Set your email first:  echo 'contact_email: \"you@post.bgu.ac.il\"' > local.yaml", file=sys.stderr)
        return 2
    ctx = Ctx(cfg)
    if args.command == "status":
        pipeline.status(ctx)
        return 0
    logfile = setup_logging(ctx.work / "logs", args.command)
    log = logging.getLogger(__name__)
    log.info("paper_corpus %s, log file: %s", __version__, logfile)
    if args.retry_failed:
        log.info("Re-queued %d failed papers", ctx.state.reset_failed())

    if args.command in ("enumerate", "run"):
        pipeline.enumerate_candidates(ctx)
    if args.command in ("books", "run"):
        if args.download:
            volumes.download(ctx)
        volumes.split(ctx, pipeline.grobid_status(ctx), pipeline.process_pdf_bytes)
    if args.command in ("fetch", "run"):
        if ctx.state.count() == 0:
            print("No candidates yet: run `enumerate` first.", file=sys.stderr)
            return 2
        pipeline.fetch(ctx, args.target)
    if args.command == "reparse":
        pipeline.reparse(ctx, workers=args.workers)
    if args.command == "grobid-trial":
        from .grobid_trial import run_trial
        out = run_trial(ctx, n=args.n, venues=args.venue, workers=args.workers)
        return 0 if out else 1
    if args.command in ("export", "run"):
        pipeline.export(ctx)
    pipeline.status(ctx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
