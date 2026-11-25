"""CLI:  python -m mi_corpus <command> [--config config.yaml]

  enumerate   search Europe PMC, store every candidate with metadata, apply eligibility rules
  books       MEDINFO/MIE: cut the whole-volume PDFs in books/ into papers (--download tries to fetch them)
  fetch       download + parse full text in sampled order until the target is reached (resumable)
  reparse     re-extract PDF-based papers with GROBID (start the GROBID server first)
  export      write the dataset folder (papers.jsonl, metadata.csv, text/*.md, provenance/, README.md)
  status      counts per venue/year and top rejection reasons
  run         enumerate + books + fetch + export

Your own settings (contact_email, overrides) go in local.yaml next to config.yaml; updates never touch it.
"""

import argparse
import logging
import sys
from pathlib import Path

import yaml

from . import books, pipeline
from .util import setup_logging


def merge(base, over):
    """Recursive dict merge: values in `over` win."""
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path):
    path = Path(path)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    local = path.with_name("local.yaml")
    if local.exists():
        cfg = merge(cfg, yaml.safe_load(local.read_text(encoding="utf-8")) or {})
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mi_corpus", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["enumerate", "books", "fetch", "reparse", "export", "status", "run"])
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--target", type=int, help="override target_total (e.g. 12 for a smoke test)")
    ap.add_argument("--retry-failed", action="store_true", help="put failed papers back in the queue")
    ap.add_argument("--download", action="store_true", help="books: try to download the volume PDFs first")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.command != "status" and "your.name" in cfg.get("contact_email", ""):
        print("Set your email first:  echo 'contact_email: \"you@post.bgu.ac.il\"' > local.yaml", file=sys.stderr)
        return 2
    ctx = pipeline.Ctx(cfg)
    if args.command == "status":
        pipeline.status(ctx)
        return 0
    logfile = setup_logging(ctx.work / "logs", args.command)
    log = logging.getLogger(__name__)
    log.info("Log file: %s", logfile)
    if args.retry_failed:
        log.info("Re-queued %d failed papers", ctx.state.reset_failed())
    if args.command in ("enumerate", "run"):
        pipeline.enumerate_candidates(ctx)
    if args.command in ("books", "run"):
        if args.download:
            books.download(ctx)
        books.split(ctx, pipeline.grobid_status(ctx), pipeline.process_pdf_bytes)
    if args.command in ("fetch", "run"):
        if ctx.state.count() == 0:
            print("No candidates yet: run `enumerate` first.", file=sys.stderr)
            return 2
        pipeline.fetch(ctx, args.target)
    if args.command == "reparse":
        pipeline.reparse(ctx)
    if args.command in ("export", "run"):
        pipeline.export(ctx)
    pipeline.status(ctx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
