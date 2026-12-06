# SpecSmith Public Benchmark Suite

Binary PDFs are **never committed to Git** (enforced via `.gitignore`).
Instead, `corpus_200_manifest.json` records official public manufacturer URLs, categories, and SHA-256 checksums.

## Running Benchmarks

```bash
# Quick 5-PDF multi-vendor subset (~15 MB)
python tests/benchmark/eval_runner.py --subset quick

# Full 200-PDF multi-vendor corpus (~378 MB, 12 vendors, 15 component categories)
python tests/benchmark/eval_runner.py --subset full
```
