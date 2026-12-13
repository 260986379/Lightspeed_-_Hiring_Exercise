"""Run the whole pipeline:  python run_pipeline.py

ingest -> normalize -> link -> validate -> enrich -> analyze -> summarize

Each step reads the file written by the one before, exactly as when a step is
run on its own (python -m pipeline.<step>). The run stops at the first failure,
so data that fails validation never reaches the AI steps or the summary.

No API key is needed while the data and settings are unchanged: the AI tags and
the summary are stored in output/. New or changed feedback needs a key in .env.

Exit code: 0 = finished, 1 = a step failed, 2 = input files missing.
"""
import logging
import sys
import time
from collections.abc import Callable

import pandas as pd

from pipeline import analyze, enrich_llm, ingest, link, normalize, summarize, validate

log = logging.getLogger("run_pipeline")


def read_raw() -> pd.DataFrame:
    return pd.read_csv(ingest.OUTPUT_PATH, dtype=str, keep_default_na=False, na_values=[""])


STEPS: list[tuple[str, Callable[[], object]]] = [
    ("ingest", ingest.ingest),
    ("normalize", lambda: normalize.normalize(read_raw())),
    ("link", lambda: link.link(normalize.read_normalized())),
    ("validate", lambda: validate.validate(normalize.read_normalized(link.UNIFIED_PATH), read_raw())),
    ("enrich", lambda: enrich_llm.enrich(normalize.read_normalized(link.UNIFIED_PATH))),
    ("analyze", lambda: analyze.analyze(analyze.read_enriched())),
    ("summarize", summarize.summarize),
]


def missing_inputs() -> list[str]:
    return [spec["path"] for spec in ingest.load_config() if not (ingest.ROOT / spec["path"]).is_file()]


def main() -> int:
    missing = missing_inputs()
    if missing:
        log.error("Input files not found. The data is not in the repo: copy the provided files to\n  %s",
                  "\n  ".join(missing))
        return 2
    started = time.perf_counter()
    for number, (name, step) in enumerate(STEPS, 1):
        log.info("--- [%d/%d] %s", number, len(STEPS), name)
        try:
            step()
        except Exception as error:
            log.error("Stopped at '%s': %s: %s\nLater steps did not run, so their files in output/ are from an "
                      "earlier run.\nFull traceback: python -m pipeline.%s", name, type(error).__name__, error,
                      "enrich_llm" if name == "enrich" else name)
            return 1
    log.info("--- finished in %.0f s. Start with %s", time.perf_counter() - started,
             summarize.SUMMARY_PATH.relative_to(ingest.ROOT))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")  # Windows consoles default to a narrower encoding
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    sys.exit(main())
