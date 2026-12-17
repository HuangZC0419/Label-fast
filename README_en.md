# Label-Fast · Data Annotation & Classification Toolkit

[简体中文](README.md) · English

[![License](https://img.shields.io/badge/license-MIT-2f6feb.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/HuangZC0419/Label-fast?color=2f6feb)](https://github.com/HuangZC0419/Label-fast/releases)
[![Python](https://img.shields.io/badge/python-3.12-3776ab.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6.svg)](#)

An **offline annotation and classification platform for Chinese technical documents**. OCR, training and inference all run locally. One `start.bat` starts seven services, and any machine on the same LAN can use it from a browser.

The part that makes it different from generic annotation tools:

> **Annotations can be written back onto the original PDF.**
>
> Select text in the OCR'd Markdown on the left, see it highlighted line by line on the original PDF on the right; when done, export an “annotated PDF” that keeps the original layout with highlights and figure/table/formula boxes.

[Watch the demo (1 min 52 s, with subtitles)](https://github.com/HuangZC0419/Label-fast/releases/tag/v1.0.0) · [Quick start](#quick-start) · [Design notes](#what-problem-it-solves) · [Architecture](#architecture) · [Docs](#development-docs)

![Mixed annotation: Markdown on the left, original PDF on the right](docs/images/mixed-annotation.jpg)

## What problem it solves

There is no shortage of general-purpose annotation tools, but Chinese technical documents (GB/GJB standards, process sheets, test reports) raise three problems they usually don't address:

1. **OCR reflows the document.** A standard page contains titles, body text, tables, formulas and figures; OCR turns it into Markdown and loses the original pagination, line breaks and headers. After selecting a paragraph in Markdown, it is hard to say which page and line of the original PDF it belongs to.
2. **The deliverable is not always JSON.** Engineering often needs a printable, archivable PDF with highlights on the original document rather than a newly typeset file.
3. **Annotation and training are separate systems.** NER annotations have to be exported, cleaned and fed to a training script by hand; after training, pre-annotation means another round of import/export.

Label-Fast addresses these directly:

- Mixed annotation builds one index across OCR characters, Markdown text and original PDF coordinates, so any contiguous selection on the left (cross-line, cross-paragraph, cross-page) maps to multiple rectangles on the original PDF.
- The “annotated PDF” export overlays highlights and figure/table/formula boxes on the original file; page count, page size and original page content remain unchanged.
- Text annotations can go straight into RoBERTa-CRF training and evaluation, and a trained model can come back to the annotation UI for rule- and model-based pre-annotation.

Differences from general-purpose open-source annotation tools:

| | General open-source annotation tools | Label-Fast |
| --- | --- | --- |
| Document annotation | Text snippets, images and PDF pages, usually separate views | Markdown and original PDF side by side, sharing a character-level coordinate index |
| Annotation delivery | JSON/CSV export, original position lost | Extra export of an annotated PDF with the original layout (line-level highlights + figure/table/formula boxes) |
| Model loop | Training happens outside the tool | Annotation → RoBERTa-CRF training/evaluation → rule/model pre-annotation in one loop |
| Deployment | Docker, cloud or enterprise edition | One Windows `start.bat` for 7 services, local models, LAN ready |

## Six modules

| Module | Capabilities | Route |
| --- | --- | --- |
| Text annotation | Named entity recognition (multiple labels, per-project overlap policy), directed relation extraction | `/app/text` |
| Image annotation | Bounding boxes (multi-label, drag/resize, shortcuts), visual QA (VQA) corpora | `/app/image` |
| LLM QA | Multi-turn question/answer authoring with import/export | `/app/qa` |
| Standard classification | Reference-table validation + statistical ensemble (keyword / kNN / character n-gram Naive Bayes), results written back to Excel | `/app/classify` |
| Mixed annotation | PDF/image → MinerU OCR → Markdown; entity, relation, table, figure and formula annotation; AI assist; export Excel/ZIP/JSONL/annotated PDF | `/app/mixed` |
| Model annotation | Document parsing (layout, OCR, formula, table); RoBERTa-CRF training, continued training, evaluation, inference; rule + model fast annotation | `/app/model` |

Shared platform features: project management, JWT authentication, local model caches and multiple export formats. Mixed annotation additionally offers cross-project file search (treats `GB_T` and `GB/T` as equivalent and jumps to the target file).

## Screenshots

| Mixed annotation (Markdown + original PDF) | Text annotation (NER / relations) |
| --- | --- |
| ![Mixed annotation](docs/images/mixed-annotation.jpg) | ![Text annotation](docs/images/text-annotation.jpg) |

| Image annotation (boxes + VQA) | Model annotation (parsing / RoBERTa-CRF) |
| --- | --- |
| ![Image annotation](docs/images/image-annotation.jpg) | ![Model annotation](docs/images/model-annotation.jpg) |

## How the annotated PDF is produced

`export_annotation_overlay_pdf.py` does not re-typeset the document; it overlays on the original PDF:

1. **Character-level index**: every character from MinerU's `middle.json` keeps its page and original bbox; pages are joined into one text stream with normalized character positions (NFKC, whitespace removed, formula delimiters `$` removed).
2. **Locate**: the annotation text is matched as an exact substring; on failure an anchor plus `SequenceMatcher` fuzzy match keeps the character mapping.
3. **Multiple pages, multiple boxes**: one annotation yields rectangles on several pages and lines; line clustering, x-gap splitting within a line, and **line-by-line output** (no cross-line merging) avoid covering the gaps between lines.
4. **Cross-page and rotation**: MinerU sometimes appends continuation lines from the top of the next page to the previous page's paragraph block. A line is moved to the next page when a bottom-of-page block contains top-of-page lines (left/right switches in two-column or two-page scans are not misread as page breaks); on scanned pages with `/Rotate 90°`, display coordinates are converted back to unrotated page coordinates so highlights and tags are not rotated 90°.
5. **Completeness checks**: each annotation logs matched characters and rectangle count; partial matches warn; unmatched spans fall back to a page-margin note. Nothing is dropped silently.
6. **Overlay output**: rectangles are clipped to page bounds and drawn as translucent highlights, plus figure/table/formula boxes and a legend; the output PDF keeps the original page count and page size.

The same logic is exposed by the mixed-annotation backend at `GET /api/files/{id}/overlay-pdf`; the header button “导出标注版 PDF” calls it and hands the file to the browser. OCR results are cached per standard number in `overlay_cache/`, so repeated exports typically take 1–2 seconds.

## Recent additions

- **File classification tags and per-tag stats**: maintain global classification tags (default: 机械装配, add/delete supported); tick files in the list to classify them. The top-left stats now break down documents and knowledge per tag and show a separate formula count
- **Standard names in the file list**: each file now shows its Chinese standard title — from the official public standards system when available, otherwise extracted from OCR text (including titles split across lines or noisy cover pages)
- **Annotated PDF export**: original-layout highlights, line-level mapping, cross-page correction, formula alignment
- **File search**: instant dropdown in the header, jumps across projects and highlights the target file
- **AI-assisted annotation** (optional): chapter-level document aggregation with DeepSeek suggestions for entities/relations
- **Formula annotations**: inline formula LaTeX is indexed, so annotations containing formulas match exactly
- **Rotated scans**: pages with `/Rotate 90°` draw highlights and tags in display coordinates; two-page scans are no longer misread as page breaks
- **Directory migration fix**: legacy UUID folder remnants no longer produce errors on every start

## Quick start

**Requirements**: Windows 10/11, conda env `CFwin11` (Python 3.12), Node.js 18+ (frontend development only), optional NVIDIA GPU (MinerU and training default to CUDA).

Python dependencies (install the modules you need):

```bat
pip install -r backend\requirements.txt
pip install -r GB_fenlei\backend\requirements.txt
pip install -r mixed_annotation\backend\requirements.txt
pip install -r mixed_annotation\ocr_worker\requirements.txt
pip install -r model_annotation\backend\requirements.txt
```

### One-click start

Double-click `start.bat` in the repository root (or run `start.bat --check` to only probe ports). The script:

1. probes seven ports and shifts a busy port to the next free one;
2. starts each service as a Windows Terminal tab (falls back to separate windows when `wt.exe` is missing);
3. starts the model-annotation backend first for warm-up, then the frontend after MinerU passes its health check;
4. prints the actual addresses in use.

Open the printed frontend address (default <http://localhost:5175>). Ports may have shifted; **use the addresses printed in the startup window**.

| Service | Default URL | Description |
| --- | --- | --- |
| Frontend | <http://localhost:5175> | Vue 3 single-page app |
| Main backend API | <http://localhost:3002> | Text / image / QA annotation + SPA hosting |
| Standard-classification Swagger | <http://localhost:8000/docs> | Aviation standard classification |
| Mixed-annotation backend | <http://localhost:3200> | Mixed projects, files, annotations, export |
| Model-annotation backend | <http://localhost:8267> | Document parsing, NER training / inference |
| OCR worker | <http://localhost:8870> | Conversion task scheduling |
| MinerU API | <http://localhost:18000> | Resident OCR service |

### Five-minute walkthrough

1. Open **Mixed annotation** on the left, pick or create a project, and import a PDF. It joins the OCR queue and shows “完成” when done.
2. Select the file: Markdown from OCR is on the left, the original PDF on the right. Select text in the Markdown and create annotations.
3. Click **导出标注版 PDF** in the header, then download from the browser downloads bar.
4. Other modules are in the left navigation: text, image, QA, standard classification and model annotation.

For debugging services one by one, the comments at the bottom of `start.bat` list the equivalent manual commands with all environment variables.

## Architecture

One Vue 3 frontend, four independent FastAPI backends and a MinerU OCR engine. Services are decoupled, can be started individually, or launched together by `start.bat`.

```mermaid
flowchart LR
    U["Browser / LAN devices"] --> F["Vue 3 frontend :5175<br/>Vite proxy"]
    F -->|/api| A["Main backend :3002<br/>text · image · QA"]
    F -->|/gb-api| B["Classification backend :8000"]
    F -->|/mix-api| C["Mixed backend :3200"]
    F -->|/model-api| D["Model backend :8267"]
    C --> W["OCR worker :8870"]
    W --> M["MinerU API :18000"]
    D --> M
    C --- S[("Project data<br/>annotations.json · Markdown · OCR cache")]
```

The frontend uses relative paths plus a Vite proxy: `API_BASE` is an empty string, the browser only talks to the frontend port, and API requests are forwarded locally by Vite. The dev server binds `0.0.0.0`, so other devices on the same network can open the frontend address directly.

| Proxy prefix | Target |
| --- | --- |
| `/api`, `/minimind` | Main backend `BACKEND_PORT` |
| `/gb-api` | Classification backend `GB_BACKEND_PORT` |
| `/mix-api` | Mixed backend `MIX_BACKEND_PORT` |
| `/model-api` | Model backend `MODEL_BACKEND_PORT` |

## Data and models (not tracked by git)

These directories are large or runtime-generated and are excluded by `.gitignore`; copy them with the repository or let them be generated on first run:

| Directory | Description | Approx. size |
| --- | --- | --- |
| `mixed_annotation/models/` | MinerU / Torch offline model cache | ~2.16 GB |
| `mixed_annotation/ocr_worker/models/` | Paddle layout and table model cache | ~0.25 GB |
| `model_annotation/backend/models/` | RoBERTa backbone and trained models | ~2.36 GB |
| `mixed_annotation/backend/data/` | Mixed-annotation runtime project data | grows with projects |
| `model_annotation/input/`, `model_annotation/output/` | Parsing samples and results | ~14 MB / 79 MB |
| `frontend/node_modules/`, `frontend/.npm-cache/` | Frontend dependencies and cache | — |

## Repository layout

```text
Data annotation & classification toolkit/   # repository root (codename Label-Fast)
├─ start.bat                       one-click launcher for 7 services
├─ backend/                        main backend: text / image / QA annotation + SPA + JWT
├─ frontend/                       Vue 3 + TypeScript + Vite 6 SPA
│  ├─ src/modules/gb-fenlei/       standard-classification frontend module
│  ├─ src/modules/mixed-annotation/ mixed-annotation frontend module
│  ├─ src/modules/model-annotation/ model-annotation frontend module
│  └─ vite.config.ts               ports and proxy configuration (env-driven)
├─ GB_fenlei/                      classification module (FastAPI backend + samples)
├─ mixed_annotation/               mixed module (backend + OCR worker + model caches)
├─ model_annotation/               model module (document parsing + NER training)
├─ docs/
│  ├─ images/                      README screenshots
│  ├─ deepseek-harness/            design specs and implementation plans
│  └─ 数据集标注平台_软件设计文档.md  overall software design
├─ export_annotation_overlay_pdf.py overlay annotation script (annotated PDF)
├─ export_annotation_pdfs.py       batch export of annotated PDFs
├─ export_annotation_summary.py    annotation summary export
├─ print_pdfs.ps1                  batch printing via SumatraPDF
├─ 软件示例/                        sample data for each annotation mode
└─ README.md / README_en.md / LICENSE
```

## Development docs

| Document | Contents |
| --- | --- |
| [docs/数据集标注平台_软件设计文档.md](docs/数据集标注平台_软件设计文档.md) | Overall design: modules, APIs, deployment, frontend conventions |
| [docs/deepseek-harness/specs/](docs/deepseek-harness/specs/) | Design specs for each iteration |
| [docs/deepseek-harness/plans/](docs/deepseek-harness/plans/) | Step-by-step implementation plans |
| [mixed_annotation/docs/](mixed_annotation/docs/) | Mixed-annotation API and design notes |
| [model_annotation/docs/](model_annotation/docs/) | Model-annotation design manual and history |

Module READMEs: [GB_fenlei](GB_fenlei/README.md), [mixed_annotation](mixed_annotation/README.md), [model_annotation](model_annotation/README.md).

## Development and testing

- Mixed-annotation backend: `cd mixed_annotation\backend && pytest tests -q` (currently 342 passed / 95 subtests)
- Frontend: `cd frontend && npm run typecheck && npm run build`
- Documentation and code comments are in Simplified Chinese; commit prefixes use `feat:` / `fix:` / `docs:` / `chore:`.

## FAQ

**Ports are not the defaults.**
The launcher probes ports and shifts busy ones; use the addresses printed in the startup window.

**MinerU health check fails.**
`start.bat` falls back to subprocess mode and lowers OCR concurrency to 1; functionality remains, only conversion slows down. A resident API that fails to start usually means missing model caches or insufficient GPU memory — check `mixed_annotation/models/`.

**Can it run without a dedicated GPU?**
Yes. Set `MINERU_DEVICE_MODE` to `cpu` in `start.bat`; OCR and training will be slower.

**How do other machines on the LAN access it?**
The frontend binds `0.0.0.0`; visit `http://<host-ip>:<frontend-port>` from the same network. API calls are forwarded by the local Vite proxy, so backend ports do not need to be opened.

## Known limitations

- Local model caches are large (about 4.8 GB in total) and are not distributed with the repository.
- Very long PDFs (200+ pages) are heavy for a single MinerU run; split the file or convert in batches.
- AI-assisted annotation is optional and needs a DeepSeek API key (`DEEPSEEK_API_KEY`, or a root `API.txt` excluded by `.gitignore`).
- Verified mainly on Windows 10/11 with conda; Linux / macOS are not systematically tested.

## Roadmap

- Chunked OCR for very large PDFs (submit page ranges to MinerU and merge results)
- More export formats (COCO, LLM fine-tuning corpora, etc.)
- Linux / macOS launch scripts and a Docker image
- User roles and operation audit
- More ready-to-use Chinese base models

## Contributing

Issues and PRs are welcome. Before submitting:

1. describe the reproduction or use case;
2. run `pytest` for backend changes and `npm run typecheck` + `npm run build` for frontend changes;
3. follow the existing Chinese comments and commit prefix conventions.

If this project helps you, a Star or an Issue is a great way to show support.

## License

Original code in this repository is released under the [MIT License](LICENSE).

Third-party components keep their own licenses: MinerU (MinerU Open Source License, Apache-2.0 based with additional terms; used as an optional OCR engine via a separate process, its source and model weights are not distributed here), PaddleOCR (Apache-2.0), PyTorch (BSD-3-Clause), Hugging Face Transformers (Apache-2.0), etc. Sample documents and screenshots in the repository remain the property of their original publishers and are used for demonstration only.

## Credits

Thanks to MinerU, PaddleOCR, Hugging Face, Vue, FastAPI and the other open-source projects involved; and to everyone who filed issues or suggested improvements.

## Conventions

- Official name: **数据标注与分类工具** (Data Annotation & Classification Toolkit); codename / repository: **Label-Fast**.
- Developed and maintained with **DeepSeek Harness**; local config directory `.deepseek-harness/`.
