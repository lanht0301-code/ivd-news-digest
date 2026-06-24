# 架构详解 — 国际IVD/NGS行业动态收集智能体

> 本文档面向开发者，详细说明项目的架构设计、关键设计决策和扩展方法。

---

## 管线总览

```
main.py:run_pipeline()
  ├── Step 1: load_sources_from_config()  → 加载启用的数据源
  ├── Step 2: fetcher.fetch_all()         → 多策略抓取
  ├── Step 3: fetcher.enrich_content()    → 抓取详情页正文+日期
  ├── Step 4: filter.apply_all()          → 五级过滤链
  ├── Step 5: 按日期排序
  ├── Step 6: translator.translate_all()  → DeepSeek 摘要
  └── Step 7: formatter.save_*()          → Markdown + Word 输出
```

---

## 模块详解

### 1. 数据模型 (`sources.py`)

定义两个核心数据类：

- **`SectionConfig`**：单个板块的 CSS 选择器配置（文章容器、标题、链接、日期、摘要、正文）
- **`SourceConfig`**：完整的数据源配置（名称、URL、类型、板块列表、RSS 配置）

`load_sources_from_config()` 读取 YAML，只返回 `enabled: true` 的源。

### 2. 抓取引擎 (`fetcher.py`)

最复杂的模块（约 1390 行），每个数据源 **4 级抓取策略**（按优先级回退）：

#### 策略 1：Serper.dev Google Search API（首选）

- 端点：`POST https://google.serper.dev/search`
- 搜索词从 5 个维度硬编码生成（不由 config.yaml 驱动）：
  - **监管审批**：FDA approval CDx, breakthrough device, CE-IVDR, 510(k), PMA
  - **技术应用**：MRD detection, WGS, liquid biopsy, NGS panel, ctDNA/cfDNA, spatial biology
  - **并购合作**：acquisition, partnership, collaboration, merger, strategic alliance
  - **资本融资**：funding, IPO, investment round, venture capital, revenue growth
  - **头部公司**：Illumina, Guardant, Foundation Medicine, Tempus, Roche, Thermo Fisher 等
- 时间约束：`tbs: qdr:w`（限定过去一周）

#### 策略 2：DuckDuckGo 搜索（免费回退）

通过 `ddgs` 库调用，`timelimit="w"` 约束时间窗口。Serper 不可用时自动启用。

#### 策略 3：RSS/Atom Feed 解析

- RSS 2.0：解析 `<channel><item>` 结构
- Atom：带 namespace 解析 `<entry>`
- 失败 → 触发下一级回退

#### 策略 4：HTML 板块抓取（最终回退）

- HTTP 回退链：`curl_cffi`（Chrome TLS 指纹）→ `cloudscraper`（Cloudflare 绕过）→ `requests`（原生）

#### 核心数据类：NewsItem

```python
@dataclass
class NewsItem:
    title: str               # 新闻标题
    url: str                 # 原文链接
    source: str              # 来源名称
    section: str             # 来源板块
    publish_date: datetime   # 发布日期
    summary: str             # 摘要/搜索片段
    content: str             # 正文

    def get_body_text(self) -> str:
        """返回最佳可用文本：content > summary > meta_description"""
```

`__hash__`/`__eq__` 基于 URL，支持自动去重。

#### 防 Paywall 劣化

Serper 条目抓取详情页后，比较正文与搜索 snippet 长度——若详情页更短（被 paywall 截断），保留 snippet。

### 3. 过滤链 (`filter.py`)

入口 `Filter.apply_all()`，依次执行 5 级过滤：

#### 过滤器 1：`by_date()` — 严格日期过滤

- 只保留 `[start_date, end_date]` 范围内的新闻
- **Serper/DDG 无日期条目直接放行**（搜索参数已约束时间窗口）
- HTML/RSS 无日期条目直接丢弃

#### 过滤器 2：`by_quality()` — 非新闻内容排除

- 排除：招聘帖、白皮书/电子书推广、网络研讨会、行业报告/买家指南
- 排除：Serper snippet < 80 字符的条目

#### 过滤器 3：`by_relevance()` — 关键词相关性

标题+摘要+正文必须命中至少 1 个 config.yaml 中的行业关键词。

#### 过滤器 4：`by_exclusion()` — 中国企业智能过滤

不是简单的一刀切黑名单，而是三层逻辑：

| 命中组合 | 判定 | 说明 |
|---------|------|------|
| 纯国内关键词（NMPA、集采等） | **排除** | 纯国内市场动态 |
| 中国企业名 + 出海关键词（FDA、CE-IVDR等） | **保留** | 出海动态 |
| 中国企业名无出海关键词 | **排除** | 纯国内新闻 |
| 无中国企业名、无国内关键词 | **保留** | 非中国相关 |

#### 过滤器 5：`deduplicate()` — 标题相似度去重

`SequenceMatcher` 计算标题相似度，≥0.75 视为重复，保留正文更长的条目。

### 4. 翻译/摘要 (`translator.py`)

通过 OpenAI 兼容客户端调用 DeepSeek：

```
system_prompt（角色定义 + 规则）+ user_message（新闻正文 + 元数据）
  → DeepSeek API → 中文摘要（~200字）
```

- 模型：`deepseek-chat`
- Max tokens：2048
- Temperature：0.5
- 正文截断：4000 字符
- 容错：API Key 未配置 → 模拟模式

### 5. 格式化输出 (`formatter.py`)

输出固定模板格式：

```markdown
三、国际部分

【1】公司名：核心事件概括
6月10日，事件描述。技术/产品细节。商业或临床意义。
原文链接：
https://...
```

双格式输出：Markdown + Word（A4，16pt 标题，10.5pt 正文，蓝色链接）。

---

## 关键设计决策

### 1. 搜索优先于爬取

Serper.dev API 是主要数据来源，HTML 抓取和 RSS 仅为回退手段。搜索词在 `fetcher.py:_build_search_queries()` 中硬编码为 5 个维度。

### 2. 日期信任模型

- Serper 和 DDG 结果即使无显式日期也放行 → 搜索参数已限定时间窗口
- HTML/RSS 无日期直接丢弃 → 无法确定时效性

### 3. 中国企业智能过滤

中国企业名 + 国际/出海关键词同时出现时保留 → 捕获海外市场准入、出口、法律纠纷等新闻。

### 4. API 成本控制

所有关键词和正则过滤在调用 LLM 之前完成。每条新闻独立调用一次 DeepSeek。

### 5. HTTP 抗反爬

三种后端逐级升级：`curl_cffi` → `cloudscraper` → `requests`。

### 6. 防 Paywall 劣化

详情页正文比搜索 snippet 还短时，保留 snippet 作为正文。

---

## 扩展指南

### 添加新数据源

1. 在 `config.yaml → sources` 添加新条目：

```yaml
sources:
  new_source:
    enabled: true
    name: "新数据源"
    base_url: "https://example.com"
    type: "html"
    sections:
      - name: "news"
        url: "https://example.com/news"
        article_selector: "article.news-item"
        title_selector: "h2 a"
        link_selector: "h2 a"
        date_selector: "time, .date"
        summary_selector: ".excerpt"
        content_selector: ".article-body p"
    rss_url: "https://example.com/rss"        # 可选
```

2. Serper 搜索词自动生成（`site:{裸域名} + 5维关键词`），无需手动配置
3. 如需自定义搜索词，可配 `search_queries: ["关键词1", "关键词2"]` 用于 DDG 回退

### 添加新行业关键词

在 `config.yaml → keywords` 列表中追加，会自动用于相关性过滤。

### 添加中国企业名/排除规则

在 `config.yaml → exclude_keywords` 的对应子列表中追加即可。
