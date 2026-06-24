# 🌍 International IVD/NGS Industry News Digest

> An automated weekly news intelligence tool for the global In Vitro Diagnostics (IVD) and Next-Generation Sequencing (NGS) industry.

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[中文文档](README_CN.md)

---

## 📌 Overview

A local Python CLI tool that automatically collects international IVD/NGS industry news every week. It searches target data sources via **Serper.dev Google Search API**, applies a **five-stage filtering pipeline**, generates **Chinese-language summaries (~200 words)** via **DeepSeek**, and outputs formatted **Markdown + Word** weekly reports.

### Core Pipeline

```
Search (time-constrained) → Filter (date→quality→relevance→smart Chinese exclusion→dedup) → Summarize (DeepSeek) → Output (.md + .docx)
```

## ✨ Features

- 🔍 **Multi-strategy search**: Google Search API → DuckDuckGo → RSS/Atom → HTML scraping with automatic fallback
- 🧹 **Five-stage filtering**: Date validation → content quality → keyword relevance → smart Chinese enterprise filtering → title similarity dedup
- 🤖 **AI-powered summarization**: DeepSeek generates ~200-word Chinese industry summaries
- 📄 **Dual-format output**: Markdown + Word (.docx) with professional formatting
- 🌐 **Anti-scraping protection**: Three-tier HTTP backend (`curl_cffi` → `cloudscraper` → `requests`)
- 💰 **Cost-effective**: All keyword/regex filtering completes before any LLM API call
- 🧠 **Smart Chinese company filter**: Not a simple blocklist — preserves Chinese companies' international expansion news (FDA approvals, overseas partnerships, etc.) while excluding domestic-only coverage

## 📦 Quick Start

### Prerequisites

- Python 3.10+
- [Serper.dev API Key](https://serper.dev) (for Google Search)
- [DeepSeek API Key](https://platform.deepseek.com) (for summarization)

### Installation

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/ivd-news-digest.git
cd ivd-news-digest

# Install dependencies
pip install -r requirements.txt

# Set up configuration
cp config.example.yaml config.yaml
# Edit config.yaml and fill in your API keys:
#   - search.api_key: Your Serper.dev API key
#   - brain.api_key: Your DeepSeek API key
```

### Usage

```bash
# Run — defaults to last week (Monday–Sunday)
python main.py

# Specify a custom date range
python main.py --start 2026-06-01 --end 2026-06-07

# Dry-run mode — fetch + filter only, skip DeepSeek API calls
python main.py --dry-run

# Target a specific data source
python main.py --source genomeweb

# Use a custom config file
python main.py --config config.yaml
```

## 🏗️ Architecture

| Module | Responsibility |
|--------|---------------|
| `main.py` | CLI entry point, orchestrates the full pipeline |
| `sources.py` | Data model definitions (`SourceConfig`, `SectionConfig`) |
| `fetcher.py` | Core fetching module: 4-level strategy (Serper → DDG → RSS → HTML) |
| `filter.py` | Five-stage filtering chain (date → quality → relevance → exclusion → dedup) |
| `translator.py` | DeepSeek integration via OpenAI-compatible client |
| `formatter.py` | Markdown + Word dual-format output |

For detailed architecture, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 🗂️ Project Structure

```
ivd-news-digest/
├── config.example.yaml    # Configuration template (safe to share)
├── config.yaml            # Your local config with API keys (⚠️ DO NOT commit)
├── main.py               # CLI entry point
├── sources.py            # Data models
├── fetcher.py            # Fetching engine (~1390 lines)
├── filter.py             # Five-stage filtering chain
├── translator.py         # DeepSeek summarization
├── formatter.py          # Output formatting (Markdown + Word)
├── requirements.txt      # Python dependencies
├── output/               # Generated weekly reports
│   └── .gitkeep
└── docs/
    └── ARCHITECTURE.md   # Detailed architecture documentation
```

## ⚙️ Data Sources

Currently enabled:

| Source | Type | Status |
|--------|------|--------|
| [GenomeWeb](https://www.genomeweb.com) | Industry Media | ✅ Enabled |

Ready for expansion (pre-configured, disabled by default):

360Dx, FDA, Illumina, Thermo Fisher, Guardant Health, Tempus, Natera, Foundation Medicine, Oxford Nanopore, Sophia Genetics, Veracyte, PRNewswire, BusinessWire

## 🔧 Configuration

Copy `config.example.yaml` to `config.yaml` and customize:

```yaml
# API Keys (required)
search:
  api_key: "YOUR_SERPER_API_KEY_HERE"

brain:
  api_key: "YOUR_DEEPSEEK_API_KEY_HERE"

# Data sources — set enabled: true to activate
sources:
  genomeweb:
    enabled: true
  dx360:
    enabled: false  # ← change to true to enable
```

## 🛡️ Security

- **NEVER commit `config.yaml`** — it contains real API keys
- The `.gitignore` file is pre-configured to exclude `config.yaml`, output files, and logs
- Use `config.example.yaml` as a template for sharing configuration structure

## 📊 Sample Output

```markdown
三、国际部分

【1】Foundation Medicine: FDA Approves CDx for EGFR Mutations in NSCLC
6月17日，FDA批准了Foundation Medicine的FoundationOne CDx作为...
原文链接：
https://www.genomeweb.com/...

【2】10x Genomics, Cleveland Clinic Seek Spatial Biomarkers...
6月17日，10x Genomics宣布与克利夫兰诊所合作...
```

## 🤝 Contributing

Contributions are welcome! Areas for contribution:

- Adding new data sources (see [Architecture docs](docs/ARCHITECTURE.md))
- Improving filter patterns for non-news content
- Adding support for new output formats (PDF, HTML, etc.)
- Bug fixes and performance improvements

## 📄 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

## 🙏 Acknowledgments

- [Serper.dev](https://serper.dev) for Google Search API
- [DeepSeek](https://deepseek.com) for LLM-powered summarization
- [GenomeWeb](https://www.genomeweb.com) as the primary news source

---

**Made with ❤️ for the IVD/NGS community**
