"""Command line:  python -m paper_corpus <command> [options]

  enumerate      list every paper of every venue, store metadata, apply the metadata rules
  books          venues with volume_files: cut whole proceedings PDFs in books/ into papers
                 (--download first tries to download the volumes; --replace-direct also replaces papers
                 that came from repository copies with the published version from the volume)
  fetch          download + parse full text in queue order until the target is met (resumable)
  reparse        re-extract every PDF-based paper with GROBID (start GROBID first);
                 --xml: re-parse every journal paper from the cached XML instead (offline, after a parser fix)
  grobid-trial   compare GROBID with PyMuPDF on a sample of cached PDFs; writes a report, changes nothing
  export         write the dataset/ folder (papers.jsonl, metadata.csv, text/*.md, provenance/, README.md)
  validate       check every exported paper for junk and draw a hand-check sample (--score FILE: estimate x)
  status         counts per venue/year and the most common exclusion reasons
  run            enumerate + books + fetch + export

Examples:
  python -m paper_corpus enumerate
  python -m paper_corpus fetch --target 12          # smoke test: a few papers per venue
  python -m paper_corpus grobid-trial --n 10 --venue mie
  python -m paper_corpus reparse --workers 4
  python -m paper_corpus validate                    # then label the sample and:
  python -m paper_corpus validate --score work/validation/<time>/audit_sample.csv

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

COMMANDS = ["enumerate", "books", "fetch", "reparse", "grobid-trial", "export", "validate", "status", "run"]
NEEDS_EMAIL = {"enumerate", "books", "fetch", "run"}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="paper_corpus", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("--config", default="config.yaml", help="config file: config.yaml (medical) or config_ml.yaml (ML venues); local files are read next to it")
    ap.add_argument("--target", type=int, help="fetch: override target_total (e.g. 12 for a smoke test)")
    ap.add_argument("--retry-failed", action="store_true", help="put failed papers back in the queue first")
    ap.add_argument("--download", action="store_true", help="books: try to download the volume PDFs first")
    ap.add_argument("--replace-direct", action="store_true",
                    help="books: re-cut papers already taken from repository copies, from the published volume")
    ap.add_argument("--xml", action="store_true", help="reparse: re-parse journal papers from the cached XML")
    ap.add_argument("--workers", type=int, help="reparse/grobid-trial: parallel GROBID requests")
    ap.add_argument("--n", type=int, default=10, help="grobid-trial: number of papers to compare")
    ap.add_argument("--venue", action="append", help="grobid-trial: only these venues (repeatable)")
    ap.add_argument("--score", metavar="AUDIT_CSV", help="validate: estimate x from a labelled audit_sample.csv")
    ap.add_argument("--audit", default="30,30,60", metavar="S,F,C",
                    help="validate: papers to sample from the severe, flagged and clean groups (default 30,30,60)")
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
        volumes.split(ctx, pipeline.grobid_status(ctx), pipeline.process_pdf_bytes,
                      replace_direct=args.replace_direct)
    if args.command in ("fetch", "run"):
        if ctx.state.count() == 0:
            print("No candidates yet: run `enumerate` first.", file=sys.stderr)
            return 2
        pipeline.fetch(ctx, args.target)
    if args.command == "reparse":
        if args.xml:
            pipeline.reparse_xml(ctx)
        else:
            pipeline.reparse(ctx, workers=args.workers)
    if args.command == "grobid-trial":
        from .grobid_trial import run_trial
        out = run_trial(ctx, n=args.n, venues=args.venue, workers=args.workers)
        return 0 if out else 1
    if args.command == "validate":
        from .validate import run_validation, score_audit
        if args.score:
            res = score_audit(args.score)
            print(f"x = {100 * res['x']:.1f}%  (95% CI {100 * res['ci_low']:.1f}% to {100 * res['ci_high']:.1f}%)"
                  f"  -> details in {args.score.rsplit('/', 1)[0]}/score.md")
            return 0
        s, f, c = (int(v) for v in args.audit.split(","))
        return 0 if run_validation(ctx, {"severe": s, "flagged": f, "clean": c}) else 1
    if args.command in ("export", "run"):
        pipeline.export(ctx)
    pipeline.status(ctx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
