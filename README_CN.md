# 🌍 国际IVD/NGS行业动态收集智能体

> 每周自动收集全球IVD（体外诊断）和NGS（下一代测序）行业新闻的中文周报工具。

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[English](README.md)

---

## 📌 项目简介

一个本地 Python CLI 工具，每周自动收集国际 IVD/NGS 行业新闻。通过 **Serper.dev Google Search API** 搜索数据源，经**五级过滤链**筛选后，由 **DeepSeek** 翻译为中文并生成 ~200 字行业摘要，最终输出固定格式的 **Markdown + Word** 周报。

### 核心管线

```
搜索（时间约束）→ 过滤（日期→质量→关键词→中国企业智能排除→去重）→ 摘要（DeepSeek）→ 输出（.md + .docx）
```

## ✨ 核心特性

- 🔍 **多策略搜索**：Google Search API → DuckDuckGo → RSS/Atom → HTML 抓取，自动回退
- 🧹 **五级过滤链**：日期验证 → 内容质量 → 关键词相关性 → 中国企业智能过滤 → 标题相似度去重
- 🤖 **AI 摘要**：DeepSeek 将英文新闻翻译并生成为 200 字中文摘要
- 📄 **双格式输出**：Markdown + Word (.docx)，专业排版
- 🌐 **反爬保护**：三级 HTTP 后端（`curl_cffi` → `cloudscraper` → `requests`）
- 💰 **成本优化**：所有关键词和正则过滤在调用 LLM 之前完成
- 🧠 **中国企业智能过滤**：非一刀切黑名单——保留中国企业出海动态（FDA批准、海外合作等），排除纯国内新闻

## 📦 快速开始

### 环境要求

- Python 3.10+
- [Serper.dev API Key](https://serper.dev)（Google 搜索）
- [DeepSeek API Key](https://platform.deepseek.com)（AI 摘要）

### 安装

```bash
# 克隆仓库
git clone https://github.com/YOUR_USERNAME/ivd-news-digest.git
cd ivd-news-digest

# 安装依赖
pip install -r requirements.txt

# 配置
cp config.example.yaml config.yaml
# 编辑 config.yaml，填入你的 API Key：
#   - search.api_key: Serper.dev API Key
#   - brain.api_key: DeepSeek API Key
```

### 使用

```bash
# 运行 — 默认收集上周新闻（周一至周日）
python main.py

# 指定日期范围
python main.py --start 2026-06-01 --end 2026-06-07

# 干跑模式 — 仅抓取+过滤，不调用翻译API
python main.py --dry-run

# 指定数据源
python main.py --source genomeweb

# 使用自定义配置文件
python main.py --config config.yaml
```

## ⚠️ 安全提醒

- **切勿将 `config.yaml` 提交到 Git**——它包含真实的 API Key
- `.gitignore` 已预设排除 `config.yaml`、输出文件和日志
- 使用 `config.example.yaml` 作为分享配置结构的模板

## 📄 许可证

MIT License — 详见 [LICENSE](LICENSE)

## 🙏 致谢

- [Serper.dev](https://serper.dev) — Google Search API
- [DeepSeek](https://deepseek.com) — LLM 摘要生成
- [GenomeWeb](https://www.genomeweb.com) — 主要新闻来源
