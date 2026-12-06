# Third-Party Notices

SpecSmith is licensed under the Apache License, Version 2.0.

## License Hygiene Policy

SpecSmith's core and optional extras strictly prohibit copyleft (GPL, AGPL, LGPL)
Python dependencies such as PyMuPDF/fitz, MinerU, or EasyOCR.

## Binary & Transitive Redistribution Notes

If you redistribute SpecSmith as a standalone container image or frozen binary
bundle, retain the upstream third-party notices for these components:

- **pypdfium2 / Chromium PDFium** (`Apache-2.0` / `BSD-3-Clause`):
  Retain `LicenseRef-PdfiumThirdParty.txt` bundled with `pypdfium2`.
- **Pillow** (`HPND` / `MIT-CMU`) and **certifi** (`MPL-2.0`):
  Permissive / file-level weak-copyleft runtime dependencies.
- **Optional `[ocr]` extra (`rapidocr` + `onnxruntime`)**:
  If `opencv-python` / `opencv-python-headless` binary wheels are bundled inside
  a redistributed container or executable, review OpenCV's bundled native codec
  notices (e.g., FFmpeg LGPL notice) in the wheel's `LICENSE-3RD-PARTY.txt`.
