# Third-party notices (document features)

This file records the licences of the libraries the document features depend on. It is an engineering
record, not legal advice; have counsel review it before any commercial distribution, in particular for a
bundled Windows desktop build.

## pypdfium2 5.15.2 — PDF text extraction (`app/files/extract.py`)

- **Declared licence:** `BSD-3-Clause, Apache-2.0, dependency licenses` (package metadata).
- **What it bundles:** the wheel ships a prebuilt **PDFium** binary (PDFium build 159.0.8149, from the
  pdfium-binaries project) and its bindings. PDFium itself is BSD-3-Clause / Apache-2.0 licensed; the binary
  statically includes further open-source components (for example FreeType, HarfBuzz, ICU, zlib, libpng,
  libjpeg-turbo, OpenJPEG, LittleCMS, libtiff, Abseil), each with its own permissive licence.
- **Notices to ship:** the full set of licence texts shipped in the wheel is copied unchanged to
  `third_party/pypdfium2/` (`LICENSES/` for pypdfium2 itself, `BUILD_LICENSES/` for PDFium and the
  components built into the binary). Any redistribution of the application, including a Windows desktop
  installer or a container image, should include these files (or an equivalent notice page) with the
  product. The `BUILD_LICENSES` folder lists components for several platforms; it is shipped whole so the
  notice is complete for every wheel.
- **Copyright attribution (kept here because it is not in the licence files):** the wheel's
  `LICENSES/BSD-3-Clause.txt` is the unfilled SPDX template (`Copyright (c) <year> <owner>`). The real holder
  appears only in the package's source headers (`SPDX-FileCopyrightText: 2026 geisserml`,
  `SPDX-License-Identifier: Apache-2.0 OR BSD-3-Clause`). Those headers are lost if the Python files are
  frozen to bytecode, so this notice carries it: **pypdfium2, Copyright 2026 geisserml and the pypdfium2
  contributors, available under Apache-2.0 or BSD-3-Clause (our choice of either).**
- **PDFium binary packaging:** the Windows `pdfium.dll` comes from the pdfium-binaries project (MIT,
  Copyright 2014-2026 Benoit Blanchon; text in `third_party/pypdfium2/BUILD_LICENSES/pdfium-binaries.txt`).
  PDFium is Copyright The PDFium Authors (BSD-style, `BUILD_LICENSES/pdfium.txt`).
- **Why it replaced PyMuPDF:** PyMuPDF is dual-licensed AGPL-3.0 / Artifex commercial; this implementation
  needs neither the AGPL obligations nor a commercial licence for text extraction.

## ReportLab 5.1.2 — generated PDF reports (`app/files/report.py`)

- **Declared licence:** BSD. The licence text is copied unchanged to `third_party/reportlab/LICENSE`; keep it
  with any redistribution.

## Before a Windows installer is built (not done yet)

1. Ship `THIRD_PARTY_NOTICES.md` and `third_party/` with the product (an "About / Open-source notices" page
   or a notices folder in the install directory). Packaging tools do not copy them automatically: the
   installer spec must list them explicitly.
2. Generate a notice set for the WHOLE Python dependency tree (this file covers only the document
   libraries), e.g. with a licence-report tool over the locked environment, and review the result.
3. Include the `pdfium.dll` / `pypdfium2_raw` files unmodified and keep the licence folders next to them.
4. Have qualified counsel review the final notice set; none of this is a legal opinion.

## Notes

- Neither library is modified. PDFium is used only to read text; no script, form or action in a document is
  executed.
- Re-check this file whenever either dependency is upgraded: the bundled-component list changes between
  PDFium builds.
