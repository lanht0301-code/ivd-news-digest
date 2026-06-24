"""
网页抓取模块 — Serper.dev 搜索 + DDG + RSS/Atom + curl_cffi + BeautifulSoup。
每个数据源有独立的抓取规则。

数据获取优先级：
  1. Serper.dev Google Search API（site:域名 + 关键词组合，日期精确）
  2. DuckDuckGo 搜索（Serper 不可用时的免费回退）
  3. RSS/Atom feed（XML解析）
  4. curl_cffi (Chrome TLS fingerprint impersonation) → HTML选择器
  5. cloudscraper (Cloudflare bypass)
  6. requests (vanilla)
"""

import logging
import time
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urljoin
from html import unescape as html_unescape

from bs4 import BeautifulSoup

from sources import SourceConfig, SectionConfig

logger = logging.getLogger(__name__)

# ---- Serper.dev 搜索（首选）----
# API 端点: POST https://google.serper.dev/search
# 通过 requests 直接调用，无需额外SDK
SERPER_AVAILABLE = True
logger.info("[Fetcher] Serper.dev Google Search 可用")

# ---- DDG 搜索（Serper 回退） ----
try:
    from ddgs import DDGS
    DDG_AVAILABLE = True
    logger.info("[Fetcher] DuckDuckGo 搜索可用 (ddgs)")
except ImportError:
    try:
        from duckduckgo_search import DDGS
        DDG_AVAILABLE = True
        logger.info("[Fetcher] DuckDuckGo 搜索可用 (duckduckgo_search)")
    except ImportError:
        DDG_AVAILABLE = False
        logger.info("[Fetcher] DuckDuckGo 搜索不可用，回退到 RSS/HTML")

# ---- 可选HTTP后端 ----
try:
    from curl_cffi import requests as curl_requests
    CURL_CFFI_AVAILABLE = True
    logger.info("[Fetcher] curl_cffi 可用（TLS指纹模拟）")
except ImportError:
    CURL_CFFI_AVAILABLE = False
    logger.info("[Fetcher] curl_cffi 不可用，回退到 requests")

try:
    import cloudscraper
    CLOUDSCRAPER_AVAILABLE = True
except ImportError:
    CLOUDSCRAPER_AVAILABLE = False

import requests  # 始终作为最后回退


# ============================================================
# 数据模型
# ============================================================

@dataclass
class NewsItem:
    """单条新闻的数据结构"""
    title: str
    url: str
    source: str              # 来源名称，如 "GenomeWeb"
    section: str = ""        # 板块名称，如 "sequencing"
    publish_date: Optional[datetime] = None
    date_raw: str = ""       # 原始日期字符串
    summary: str = ""        # 摘要/预览文字
    content: str = ""        # 正文（可能为空，付费墙）
    meta_description: str = ""

    def get_body_text(self) -> str:
        """返回最完整的可用文本（正文 > 摘要 > meta description）"""
        return self.content or self.summary or self.meta_description or ""

    def __hash__(self):
        return hash(self.url)

    def __eq__(self, other):
        if isinstance(other, NewsItem):
            return self.url == other.url
        return False


# ============================================================
# 抓取引擎
# ============================================================

class Fetcher:
    """通用网页抓取器 — 多后端回退"""

    def __init__(self, config: dict):
        req_cfg = config.get("request", {})
        self.interval = req_cfg.get("interval_seconds", 2.5)
        self.max_retries = req_cfg.get("max_retries", 1)
        self.timeout = req_cfg.get("timeout_seconds", 30)
        self.user_agent = req_cfg.get(
            "user_agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )

        # 搜索配置（Serper 首选，DDG 回退）
        search_cfg = config.get("search", {})
        self.search_provider = search_cfg.get("provider", "serper")
        self.serper_api_key = search_cfg.get("api_key", "")
        self.serper_tbs = search_cfg.get("tbs", "qdr:w")
        self.search_max_results = search_cfg.get("max_results", 25)
        self.search_queries_per_source = search_cfg.get("queries_per_source", 3)
        self.all_keywords = config.get("keywords", [])
        # DDG 回退参数（保留兼容）
        self.ddg_timelimit = search_cfg.get("timelimit", "w")
        self.ddg_per_source_queries = search_cfg.get("per_source_queries", 3)

        # 基础请求头
        self.base_headers = {
            "User-Agent": self.user_agent,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;"
                "q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Cache-Control": "no-cache",
            "DNT": "1",
        }

        # 合并config中的自定义headers
        custom_headers = req_cfg.get("headers", {})
        self.base_headers.update(custom_headers)

        # 初始化各HTTP后端
        # curl_cffi session（无状态，每次请求新建）
        self._use_curl_cffi = CURL_CFFI_AVAILABLE

        # cloudscraper session
        if CLOUDSCRAPER_AVAILABLE:
            self._cloudscraper_session = cloudscraper.create_scraper(
                browser={
                    "browser": "chrome",
                    "platform": "windows",
                    "mobile": False,
                }
            )
            self._cloudscraper_session.headers.update(self.base_headers)
        else:
            self._cloudscraper_session = None

        # vanilla requests session (last resort)
        self._requests_session = requests.Session()
        self._requests_session.headers.update(self.base_headers)

    # ---------- 底层 HTTP ----------

    def fetch_page(
        self, url: str, referer: str = None, retry_count: int = 0
    ) -> Optional[str]:
        """
        抓取单个URL，返回HTML文本。
        回退链: curl_cffi -> cloudscraper -> requests
        """
        time.sleep(self.interval)

        headers = {}
        if referer:
            headers["Referer"] = referer
        else:
            from urllib.parse import urlparse
            parsed = urlparse(url)
            headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"

        # ---- 策略1: curl_cffi (TLS指纹模拟) ----
        if self._use_curl_cffi and CURL_CFFI_AVAILABLE:
            try:
                resp = curl_requests.get(
                    url,
                    headers={**self.base_headers, **headers},
                    impersonate="chrome131",
                    timeout=self.timeout,
                )
                if resp.status_code == 200 and not _is_blocked(resp.text):
                    return resp.text
                if resp.status_code in (403, 503):
                    logger.warning(
                        f"[Fetcher] curl_cffi HTTP {resp.status_code}: {url}"
                    )
                else:
                    return resp.text
            except Exception as e:
                logger.warning(f"[Fetcher] curl_cffi 失败: {url} — {e}")

        # ---- 策略2: cloudscraper (Cloudflare bypass) ----
        if CLOUDSCRAPER_AVAILABLE and self._cloudscraper_session:
            try:
                resp = self._cloudscraper_session.get(
                    url, headers=headers, timeout=self.timeout
                )
                if resp.status_code == 200 and not _is_blocked(resp.text):
                    return resp.text
                logger.warning(
                    f"[Fetcher] cloudscraper HTTP {resp.status_code}: {url}"
                )
            except Exception as e:
                logger.warning(f"[Fetcher] cloudscraper 失败: {url} — {e}")

        # ---- 策略3: vanilla requests ----
        try:
            resp = self._requests_session.get(
                url, headers=headers, timeout=self.timeout
            )
            if resp.status_code == 200:
                return resp.text
            logger.warning(
                f"[Fetcher] requests HTTP {resp.status_code}: {url}"
            )
        except Exception as e:
            logger.warning(f"[Fetcher] requests 失败: {url} — {e}")

        # ---- 重试 ----
        if retry_count < self.max_retries:
            logger.info(
                f"[Fetcher] 重试 {retry_count + 1}/{self.max_retries}: {url}"
            )
            time.sleep(5)
            return self.fetch_page(url, referer=referer, retry_count=retry_count + 1)

        logger.error(f"[Fetcher] 所有后端均失败，放弃: {url}")
        return None

    # ---------- 内容提取 ----------

    def extract_articles_from_section(
        self, html: str, source_name: str, section: SectionConfig, base_url: str
    ) -> List[NewsItem]:
        """从一个板块页面提取所有文章条目（不含正文）。"""
        soup = BeautifulSoup(html, "lxml")
        articles = soup.select(section.article_selector)

        if not articles:
            logger.warning(
                f"[Fetcher] 选择器未匹配: {section.article_selector} "
                f"在 {section.url}"
            )
            return []

        items: List[NewsItem] = []

        for article in articles:
            # --- 标题和链接 ---
            title_el = _safe_select_one(article, section.title_selector)
            link_el = _safe_select_one(article, section.link_selector)
            title = title_el.get_text(strip=True) if title_el else ""
            href = link_el.get("href", "") if link_el else ""

            if not title or not href:
                continue

            # 补全相对链接
            full_url = urljoin(base_url, href)

            # --- 日期 ---
            date_el = _safe_select_one(article, section.date_selector)
            date_raw = ""
            if date_el:
                # 优先取 datetime 属性，其次取文本
                dt = date_el.get("datetime", "")
                if dt:
                    date_raw = dt
                else:
                    date_raw = date_el.get_text(strip=True)
            # 如果没有找到日期元素，尝试从URL中提取
            if not date_raw:
                date_raw = _extract_date_from_url(full_url)

            publish_date = _parse_date(date_raw)

            # --- 摘要 ---
            summary_el = _safe_select_one(article, section.summary_selector)
            summary = summary_el.get_text(" ", strip=True) if summary_el else ""

            # --- meta description ---
            meta_desc = ""
            meta_el = soup.select_one(section.meta_description_selector)
            if meta_el:
                meta_desc = meta_el.get("content", "")

            # 去重：同URL只保留一个
            if any(it.url == full_url for it in items):
                continue

            item = NewsItem(
                title=title,
                url=full_url,
                source=source_name,
                section=section.name,
                publish_date=publish_date,
                date_raw=date_raw,
                summary=summary,
                meta_description=meta_desc,
            )
            items.append(item)

        logger.info(
            f"[Fetcher] {source_name}/{section.name}: "
            f"提取到 {len(items)} 条文章"
        )
        return items

    def fetch_article_detail(
        self, url: str, referer: str = None
    ) -> Optional[dict]:
        """
        抓取单篇文章详情页，返回 dict: { content, date, meta_description }。
        同时从meta标签提取发布时间。
        """
        html = self.fetch_page(url, referer=referer)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        # ---- 提取日期 ----
        # 1. meta 标签发布时间（最可靠）
        date_meta_selectors = [
            "meta[property='article:published_time']",
            "meta[name='article:published_time']",
            "meta[name='pubdate']",
            "meta[name='publish_date']",
            "meta[name='dc.date']",
            "meta[name='date']",
            "meta[property='og:article:published_time']",
        ]
        publish_date = None
        date_raw = ""
        for sel in date_meta_selectors:
            meta_el = soup.select_one(sel)
            if meta_el and meta_el.get("content", ""):
                date_raw = meta_el["content"]
                publish_date = _parse_date(date_raw)
                if publish_date:
                    break

        # 2. time 元素
        if not publish_date:
            for time_el in soup.select("time"):
                dt = time_el.get("datetime", "")
                if dt:
                    publish_date = _parse_date(dt)
                else:
                    publish_date = _parse_date(time_el.get_text(strip=True))
                if publish_date:
                    date_raw = time_el.get("datetime", time_el.get_text(strip=True))
                    break

        # 3. 常见日期class
        if not publish_date:
            for cls_sel in [".published", ".date", ".post-date", ".entry-date", ".article-date"]:
                el = soup.select_one(cls_sel)
                if el:
                    text = el.get_text(strip=True)
                    publish_date = _parse_date(text)
                    if publish_date:
                        date_raw = text
                        break

        # 4. 页面文本中的日期正则
        if not publish_date:
            page_text = soup.get_text(" ", strip=True)[:2000]
            date_raw = _extract_date_from_text(page_text)
            if date_raw:
                publish_date = _parse_date(date_raw)

        # ---- 提取 meta description ----
        meta_desc = ""
        meta_desc_el = soup.select_one("meta[name='description']")
        if meta_desc_el:
            meta_desc = meta_desc_el.get("content", "")

        # ---- 提取正文 ----
        content = self._extract_content(soup)

        return {
            "content": content or "",
            "publish_date": publish_date,
            "date_raw": date_raw,
            "meta_description": meta_desc,
        }

    @staticmethod
    def _extract_content(soup) -> str:
        # 尝试多种常见正文选择器
        content_selectors = [
            ".field--name-body",
            ".node__content",
            ".article-content",
            ".article__body",
            ".post-content",
            ".entry-content",
            "article .content",
            ".story-body",
        ]

        paragraphs = []
        for selector in content_selectors:
            container = soup.select_one(selector)
            if container:
                # 移除 script 和 style 标签
                for tag in container.find_all(["script", "style", "nav"]):
                    tag.decompose()
                paragraphs = container.find_all("p")
                if paragraphs:
                    break

        if not paragraphs:
            # 回退：直接取所有 <p>（可能包含非正文噪音）
            main = soup.find("main") or soup.find("article") or soup
            for tag in main.find_all(["script", "style", "nav", "header", "footer"]):
                tag.decompose()
            paragraphs = main.find_all("p")

        text = " ".join(p.get_text(" ", strip=True) for p in paragraphs if p.get_text(strip=True))

        # 限制正文长度（避免抓取过多无关内容）
        if len(text) > 10000:
            text = text[:10000]

        return text if text else None

    # ---------- Serper.dev 搜索（首选抓取方式）----------

    def fetch_serper_search(self, source: SourceConfig) -> Optional[List[NewsItem]]:
        """
        用 Serper.dev Google Search API 搜索 site:{域名} + 关键词。
        自动从 config.yaml keywords 生成搜索词，无需每个源手动配置。
        成功返回 NewsItem 列表（含精确日期），失败返回 None。
        """
        api_key = self.serper_api_key.strip()
        if not api_key:
            logger.info("[Fetcher/Serper] API Key 未配置，跳过")
            return None

        # ---- 动态生成搜索词 ----
        queries = self._build_search_queries(source.base_url)
        if not queries:
            logger.warning(
                f"[Fetcher/Serper] {source.name}: 无有效搜索词"
            )
            return None

        logger.info(
            f"[Fetcher/Serper] {source.name}: {len(queries)} 条搜索 "
            f"(tbs={self.serper_tbs}, max={self.search_max_results})"
        )

        SERPER_URL = "https://google.serper.dev/search"
        all_results: List[NewsItem] = []
        seen_urls: set = set()

        for qi, query in enumerate(queries):
            logger.info(
                f"[Fetcher/Serper] [{qi+1}/{len(queries)}] {query}"
            )

            try:
                resp = requests.post(
                    SERPER_URL,
                    headers={
                        "X-API-KEY": api_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "q": query,
                        "num": self.search_max_results,
                        "tbs": self.serper_tbs,
                    },
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                data = resp.json()
            except requests.RequestException as e:
                err_body = ""
                if hasattr(e, 'response') and e.response is not None:
                    err_body = e.response.text[:120]
                logger.warning(
                    f"[Fetcher/Serper] 请求失败 [{qi+1}]: "
                    f"{query[:60]} — {e} | body={err_body}"
                )
            except ValueError as e:
                logger.warning(
                    f"[Fetcher/Serper] JSON解析失败 [{qi+1}]: {e}"
                )
            else:
                # ---- 成功解析响应 ----
                data = resp.json()
                organic = data.get("organic", [])
                if not organic:
                    logger.info(
                        f"[Fetcher/Serper] [{qi+1}] 无结果: {query[:60]}"
                    )
                else:
                    for r in organic:
                        link = (r.get("link") or "").strip()
                        title = (r.get("title") or "").strip()
                        snippet = (r.get("snippet") or "").strip()
                        date_str = (r.get("date") or "").strip()

                        if not link or not title:
                            continue

                        # 过滤非目标域名
                        if source.base_url not in link:
                            continue

                        if link in seen_urls:
                            continue
                        seen_urls.add(link)

                        # 解析日期（如 "Jun 9, 2026" 或 "2 days ago"）
                        publish_date = _parse_date(date_str)

                        all_results.append(NewsItem(
                            title=html_unescape(title),
                            url=link,
                            source=source.name,
                            section="serper",
                            publish_date=publish_date,
                            date_raw=date_str,
                            summary=snippet,
                        ))

            # 请求间隔（无论成功失败都等待，避免触发 rate limit）
            if qi < len(queries) - 1:
                time.sleep(3.0)
            else:
                time.sleep(0.5)

        if all_results:
            logger.info(
                f"[Fetcher/Serper] {source.name}: 搜索完成，"
                f"共 {len(all_results)} 条"
            )
        else:
            logger.warning(
                f"[Fetcher/Serper] {source.name}: 无有效结果"
            )
            return None
        return all_results

    def _build_search_queries(self, domain: str) -> List[str]:
        """
        五维度关键词扩展搜索。
        格式: site:{bare_domain} {keywords}（每查询2-3词，AND语义）
        """
        bare = _extract_domain(domain)

        # 五个维度，每个维度多条搜索词
        dimensions: List[List[str]] = [
            # 维度1：监管审批
            [
                "FDA approval CDx",
                "breakthrough device designation",
                "CE-IVDR certification",
                "510(k) clearance",
                "PMA approval",
            ],
            # 维度2：技术应用
            [
                "MRD detection",
                "WGS clinical",
                "liquid biopsy",
                "NGS panel",
                "ctDNA cfDNA",
                "spatial biology",
                "digital pathology",
            ],
            # 维度3：并购合作
            [
                "acquisition",
                "partnership",
                "collaboration",
                "merger deal",
                "strategic alliance",
            ],
            # 维度4：资本融资
            [
                "funding financing",
                "IPO stock",
                "investment round",
                "venture capital",
                "revenue growth",
            ],
            # 维度5：头部公司动态
            [
                "Illumina",
                "Guardant Health",
                "Foundation Medicine",
                "Tempus",
                "Roche diagnostics",
                "Thermo Fisher",
                "Natera",
                "Exact Sciences",
                "Veracyte",
                "Oxford Nanopore",
            ],
        ]

        queries: List[str] = []
        for dim_queries in dimensions:
            for q in dim_queries:
                if len(queries) >= self.search_queries_per_source:
                    break
                queries.append(f"site:{bare} {q}")
            if len(queries) >= self.search_queries_per_source:
                break

        logger.info(
            f"[Fetcher/Serper] 生成 {len(queries)} 条搜索词（5维度）: "
            f"监管={len(dimensions[0])} 技术={len(dimensions[1])} "
            f"并购={len(dimensions[2])} 资本={len(dimensions[3])} "
            f"公司={len(dimensions[4])}"
        )
        return queries

    # ---------- DuckDuckGo 搜索（Serper 回退）----------

    def fetch_ddg_search(self, source: SourceConfig) -> Optional[List[NewsItem]]:
        """
        用 DuckDuckGo 搜索 site:{域名} + 关键词，提取新闻条目。
        成功返回 NewsItem 列表，失败返回 None（触发 RSS/HTML 回退）。
        """
        if not DDG_AVAILABLE:
            logger.info(f"[Fetcher/DDG] duckduckgo-search 未安装，跳过")
            return None

        if not source.search_queries:
            return None

        # 只取前 N 条查询（per_source_queries 控制）
        queries = source.search_queries[:self.ddg_per_source_queries]
        if not queries:
            return None

        logger.info(
            f"[Fetcher/DDG] {source.name}: 执行 {len(queries)} 条搜索 "
            f"(timelimit={self.ddg_timelimit}, max={self.ddg_max_results})"
        )

        all_results: List[NewsItem] = []
        seen_urls = set()

        try:
            with DDGS() as ddgs:
                for qi, query in enumerate(queries):
                    logger.info(
                        f"[Fetcher/DDG] [{qi+1}/{len(queries)}] {query}"
                    )
                    try:
                        results = list(ddgs.text(
                            query,
                            region="us-en",
                            timelimit=self.ddg_timelimit,
                            max_results=self.ddg_max_results,
                        ))
                    except Exception as e:
                        logger.warning(
                            f"[Fetcher/DDG] 搜索失败 [{qi+1}]: {query[:60]} — {e}"
                        )
                        continue

                    for r in results:
                        href = (r.get("href") or r.get("url") or "").strip()
                        title = (r.get("title") or "").strip()
                        body = (r.get("body") or r.get("description") or "").strip()

                        if not href or not title:
                            continue

                        # 只保留同域名的结果
                        if source.base_url not in href:
                            continue

                        if href in seen_urls:
                            continue
                        seen_urls.add(href)

                        # DDG 搜索结果不直接给日期，用 None
                        # （timelimit 参数已限制时间窗口，date 过滤会放行无日期项）
                        all_results.append(NewsItem(
                            title=title,
                            url=href,
                            source=source.name,
                            section="ddg",
                            publish_date=None,
                            date_raw="",
                            summary=body,
                        ))

                    # 请求间隔（DDG 速率限制）
                    if qi < len(queries) - 1:
                        time.sleep(1.5)

        except Exception as e:
            logger.error(f"[Fetcher/DDG] {source.name}: DDGS 会话异常 — {e}")
            if all_results:
                logger.info(
                    f"[Fetcher/DDG] 返回部分结果 ({len(all_results)} 条)"
                )
                return all_results
            return None

        if all_results:
            logger.info(
                f"[Fetcher/DDG] {source.name}: DDG 搜索完成，"
                f"共 {len(all_results)} 条（已过滤域名外和重复）"
            )
        else:
            logger.warning(f"[Fetcher/DDG] {source.name}: DDG 无有效结果")
        return all_results if all_results else None

    # ---------- RSS 解析 ----------

    def fetch_rss(self, source: SourceConfig) -> Optional[List[NewsItem]]:
        """
        抓取并解析 RSS/Atom feed。
        成功返回 NewsItem 列表，失败返回 None（触发 HTML 回退）。
        """
        if not source.rss_url:
            return None

        logger.info(
            f"[Fetcher/RSS] 尝试 RSS: {source.name} → {source.rss_url}"
        )
        xml_text = self.fetch_page(source.rss_url, referer=source.base_url)
        if not xml_text:
            logger.warning(f"[Fetcher/RSS] 无法获取 RSS feed: {source.rss_url}")
            return None

        # 尝试 RSS 2.0，失败再尝试 Atom
        items = self._parse_rss_items(xml_text, source.name, source.base_url)
        if items is not None:
            if items:
                logger.info(
                    f"[Fetcher/RSS] {source.name}: RSS 解析成功，"
                    f"提取到 {len(items)} 条新闻"
                )
            else:
                logger.warning(
                    f"[Fetcher/RSS] {source.name}: RSS feed 为空（0 条）"
                )
            return items

        items = self._parse_atom_items(xml_text, source.name, source.base_url)
        if items is not None:
            if items:
                logger.info(
                    f"[Fetcher/RSS] {source.name}: Atom 解析成功，"
                    f"提取到 {len(items)} 条新闻"
                )
            else:
                logger.warning(
                    f"[Fetcher/RSS] {source.name}: Atom feed 为空（0 条）"
                )
            return items

        logger.warning(
            f"[Fetcher/RSS] {source.name}: 无法解析 RSS/Atom 格式，"
            f"回退到 HTML 抓取"
        )
        return None

    @staticmethod
    def _parse_rss_items(
        xml_text: str, source_name: str, base_url: str
    ) -> Optional[List[NewsItem]]:
        """
        解析 RSS 2.0 feed。
        成功返回 items 列表（可能为空），失败返回 None。
        """
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        # RSS 2.0: <rss><channel><item>...
        channel = root.find("channel")
        if channel is None:
            return None  # 不是 RSS，让调用方试 Atom

        items: List[NewsItem] = []
        for item_el in channel.findall("item"):
            # 标题
            title_el = item_el.find("title")
            title = ""
            if title_el is not None and title_el.text:
                title = html_unescape(title_el.text.strip())

            # 链接
            link_el = item_el.find("link")
            link = ""
            if link_el is not None and link_el.text:
                link = link_el.text.strip()

            if not title or not link:
                continue

            # 补全相对链接（RSS通常给绝对链接，但做个防御）
            full_url = link if link.startswith("http") else urljoin(base_url, link)

            # 日期 — RSS 标准是 <pubDate> (RFC 2822)
            date_raw = ""
            publish_date = None
            pub_date_el = item_el.find("pubDate")
            if pub_date_el is not None and pub_date_el.text:
                date_raw = pub_date_el.text.strip()
                publish_date = _parse_rss_date(date_raw)

            # 摘要 — <description>（可能包含HTML）
            summary = ""
            desc_el = item_el.find("description")
            if desc_el is not None and desc_el.text:
                summary = _strip_html_tags(desc_el.text.strip())

            # 去重（同URL）
            if any(it.url == full_url for it in items):
                continue

            items.append(NewsItem(
                title=title,
                url=full_url,
                source=source_name,
                section="rss",
                publish_date=publish_date,
                date_raw=date_raw,
                summary=summary,
            ))

        return items

    @staticmethod
    def _parse_atom_items(
        xml_text: str, source_name: str, base_url: str
    ) -> Optional[List[NewsItem]]:
        """
        解析 Atom feed。
        成功返回 items 列表（可能为空），失败返回 None。
        """
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        # Atom namespace
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        # 尝试带 namespace 查找，不行就无 namespace
        entries = root.findall("atom:entry", ns)
        if not entries:
            entries = root.findall("entry")

        if not entries:
            return None  # 不是 Atom

        items: List[NewsItem] = []
        for entry in entries:

            def _find_text(tag: str) -> str:
                el = entry.find(f"atom:{tag}", ns)
                if el is None:
                    el = entry.find(tag)
                if el is not None and el.text:
                    return el.text.strip()
                return ""

            title = _find_text("title")
            if not title:
                continue
            title = html_unescape(title)

            # Atom <link> 的 href 在属性里
            link = ""
            link_el = entry.find("atom:link", ns)
            if link_el is None:
                link_el = entry.find("link")
            if link_el is not None:
                href = link_el.get("href", "")
                if href:
                    link = href.strip()
                elif link_el.text:
                    link = link_el.text.strip()

            if not link:
                # 回退：查找 <link rel="alternate" href="..."/>
                alt_links = entry.findall("atom:link", ns)
                if not alt_links:
                    alt_links = entry.findall("link")
                for l in alt_links:
                    rel = l.get("rel", "alternate")
                    if rel == "alternate" or not rel:
                        href = l.get("href", "")
                        if href:
                            link = href.strip()
                            break

            if not link:
                continue

            full_url = link if link.startswith("http") else urljoin(base_url, link)

            # 日期 — <published> 或 <updated>
            date_raw = _find_text("published") or _find_text("updated")
            publish_date = _parse_rss_date(date_raw) if date_raw else None

            # 摘要 — <summary> 或 <content>
            summary = _find_text("summary") or _find_text("content")
            summary = _strip_html_tags(html_unescape(summary))

            if any(it.url == full_url for it in items):
                continue

            items.append(NewsItem(
                title=title,
                url=full_url,
                source=source_name,
                section="rss",
                publish_date=publish_date,
                date_raw=date_raw,
                summary=summary,
            ))

        return items

    # ---------- 顶层接口 ----------

    def fetch_source(self, source: SourceConfig) -> List[NewsItem]:
        """
        抓取一个数据源，返回 NewsItem 列表。
        四级策略（按优先级回退）：
          1. Serper.dev Google Search（site:{domain} + 关键词，日期精确）
          2. DuckDuckGo 搜索（免费回退）
          3. RSS/Atom feed（XML解析）
          4. HTML 板块抓取（curl_cffi → cloudscraper → requests）
        """
        # ---- 策略 1: Serper.dev 搜索（首选）----
        serper_items = self.fetch_serper_search(source)
        if serper_items is not None:
            logger.info(
                f"[Fetcher] {source.name}: Serper 方式完成，"
                f"共 {len(serper_items)} 条"
            )
            return serper_items
        logger.info(
            f"[Fetcher] {source.name}: Serper 不可用/无结果，回退到 DDG"
        )

        # ---- 策略 2: DuckDuckGo 搜索 ----
        if source.search_queries and DDG_AVAILABLE:
            ddg_items = self.fetch_ddg_search(source)
            if ddg_items is not None:
                logger.info(
                    f"[Fetcher] {source.name}: DDG 方式完成，"
                    f"共 {len(ddg_items)} 条"
                )
                return ddg_items
            logger.info(
                f"[Fetcher] {source.name}: DDG 搜索失败/无结果，"
                f"回退到 RSS"
            )

        # ---- 策略 3: RSS feed ----
        if source.rss_url:
            rss_items = self.fetch_rss(source)
            if rss_items is not None:
                logger.info(
                    f"[Fetcher] {source.name}: RSS 方式完成，"
                    f"共 {len(rss_items)} 条，跳过 HTML 抓取"
                )
                return rss_items
            if not source.rss_fallback:
                logger.error(
                    f"[Fetcher] {source.name}: RSS 失败且 rss_fallback=off，"
                    f"放弃抓取"
                )
                return []

        # ---- 策略 4: HTML 板块抓取（最终回退）----
        logger.info(
            f"[Fetcher] {source.name}: Serper + DDG + RSS 均不可用，"
            f"回退到 HTML 板块抓取"
        )
        return self._fetch_html_sections(source)

    def _fetch_html_sections(self, source: SourceConfig) -> List[NewsItem]:
        """HTML 板块抓取（原 fetch_source 的 HTML 部分）。"""
        all_items: List[NewsItem] = []
        failed_sections: List[str] = []

        # 先访问首页建立session（获取cookies等）
        homepage_html = self.fetch_page(source.base_url, referer=None)
        if homepage_html:
            logger.info(f"[Fetcher] 首页访问成功: {source.base_url}")

        for section in source.sections:
            logger.info(
                f"[Fetcher] 抓取: {source.name} / {section.name} → {section.url}"
            )
            html = self.fetch_page(section.url, referer=source.base_url)
            if not html:
                failed_sections.append(section.name)
                continue

            items = self.extract_articles_from_section(
                html, source.name, section, source.base_url
            )
            all_items.extend(items)

        if failed_sections:
            logger.warning(
                f"[Fetcher] {source.name} 失败板块: {', '.join(failed_sections)}"
            )

        # 按URL去重
        seen = set()
        deduped: List[NewsItem] = []
        for item in all_items:
            if item.url not in seen:
                seen.add(item.url)
                deduped.append(item)

        logger.info(
            f"[Fetcher] {source.name}: 总计 {len(all_items)} 条, "
            f"去重后 {len(deduped)} 条"
        )
        return deduped

    def enrich_content(self, items: List[NewsItem]) -> List[NewsItem]:
        """
        为每条新闻抓取详情页正文 + 精确日期。
        Serper 来源：抓取详情页补充正文，但做了防 paywall 劣化处理。
        DDG 来源：已有搜索片段，跳过详情抓取。
        RSS 来源：已有摘要和日期，仅缺日期时抓详情。
        HTML 抓取来源：需要抓取详情页补充。
        """
        for item in items:
            # Serper 来源：抓取详情页获取完整正文（防 paywall 劣化）
            if item.section == "serper":
                logger.info(f"[Fetcher] Serper 来源，抓取详情页: {item.title[:60]}")
                detail = self.fetch_article_detail(item.url, referer=item.source)

                if detail:
                    detail_content = detail.get("content", "")
                    # 防 paywall 劣化：如果详情页正文比搜索片段还短，保留搜索片段
                    if len(detail_content) >= len(item.summary or ""):
                        item.content = detail_content
                        logger.info(
                            f"[Fetcher] 详情页正文 {len(detail_content)} 字，采用"
                        )
                    else:
                        # paywall 截断，保留 Serper snippet 作为正文
                        item.content = item.summary or ""
                        logger.info(
                            f"[Fetcher] 详情页正文过短({len(detail_content)}字)疑似paywall，"
                            f"保留搜索片段({len(item.summary or '')}字)"
                        )
                    # 日期保护：详情页日期非空才覆盖
                    if detail.get("publish_date"):
                        item.publish_date = detail["publish_date"]
                        item.date_raw = detail.get("date_raw", item.date_raw)
                    if detail.get("meta_description"):
                        item.meta_description = detail["meta_description"]
                else:
                    # 详情页完全抓取失败，用搜索片段作为正文
                    item.content = item.summary or ""
                    logger.info(
                        f"[Fetcher] 详情页不可用，用搜索片段代替"
                    )
                continue

            # DDG 来源：已有搜索片段作为摘要，不抓详情页
            if item.section == "ddg":
                # 将搜索片段复制到 content 字段供翻译使用
                item.content = item.summary or ""
                logger.info(f"[Fetcher] DDG 来源，跳过详情: {item.title[:60]}")
                continue

            # RSS 来源：日期和摘要已齐，仅缺日期时抓详情
            if item.section == "rss" and item.publish_date and item.summary:
                item.content = item.summary or ""
                logger.info(f"[Fetcher] RSS 来源，数据齐全，跳过详情: {item.title[:60]}")
                continue

            # HTML 来源或无日期/无摘要的：需要抓取详情页
            logger.info(f"[Fetcher] 抓取详情: {item.title[:60]}...")
            detail = self.fetch_article_detail(item.url, referer=item.source)

            if detail is None:
                logger.info(f"[Fetcher] 详情页不可用: {item.title[:60]}")
                continue

            # 更新正文
            if detail.get("content"):
                item.content = detail["content"]

            # 更新日期（详情页日期优先）
            if detail.get("publish_date"):
                item.publish_date = detail["publish_date"]
                item.date_raw = detail.get("date_raw", item.date_raw)

            # 更新 meta_description
            if detail.get("meta_description"):
                item.meta_description = detail["meta_description"]

        return items


# ============================================================
# 辅助函数
# ============================================================

def _safe_select_one(soup, selector: str):
    """安全地选择第一个元素，多个选择器（逗号分隔）依次尝试。"""
    for sel in selector.split(","):
        sel = sel.strip()
        if not sel:
            continue
        el = soup.select_one(sel)
        if el:
            return el
    return None


def _parse_relative_date(date_str: str) -> Optional[datetime]:
    """
    解析相对日期表达式。
    "3 days ago", "2 weeks ago", "yesterday", "12 hours ago", "1 month ago"
    """
    if not date_str:
        return None
    text = date_str.lower().strip()
    now = datetime.now()

    import re as _re

    # yesterday / today
    if text == "yesterday":
        return now - timedelta(days=1)
    if text == "today":
        return now

    # "X days ago"
    m = _re.match(r'(\d+)\s+days?\s+ago', text)
    if m:
        return now - timedelta(days=int(m.group(1)))

    # "X weeks ago"
    m = _re.match(r'(\d+)\s+weeks?\s+ago', text)
    if m:
        return now - timedelta(weeks=int(m.group(1)))

    # "X hours ago"
    m = _re.match(r'(\d+)\s+hours?\s+ago', text)
    if m:
        return now - timedelta(hours=int(m.group(1)))

    # "X months ago"
    m = _re.match(r'(\d+)\s+months?\s+ago', text)
    if m:
        return now - timedelta(days=int(m.group(1)) * 30)

    # "a day ago" / "an hour ago"
    m = _re.match(r'a(n?)\s+(day|hour|week|month)\s+ago', text)
    if m:
        unit = m.group(2)
        if unit == "day":
            return now - timedelta(days=1)
        if unit == "hour":
            return now - timedelta(hours=1)
        if unit == "week":
            return now - timedelta(weeks=1)
        if unit == "month":
            return now - timedelta(days=30)

    return None


def _parse_date(date_str: str) -> Optional[datetime]:
    """尝试多种常见日期格式解析（含相对日期）。"""
    if not date_str:
        return None

    date_str = date_str.strip()

    # ---- 相对日期（Serper 返回 "3 days ago", "yesterday" 等）----
    rel = _parse_relative_date(date_str)
    if rel:
        return rel

    # 尝试的格式列表（按常见度排序）
    formats = [
        "%Y-%m-%dT%H:%M:%S%z",      # ISO 8601 with timezone
        "%Y-%m-%dT%H:%M:%S",         # ISO 8601
        "%Y-%m-%dT%H:%M",            # ISO 8601 (no seconds)
        "%Y-%m-%d",                  # 2024-06-15
        "%B %d, %Y",                 # June 15, 2024
        "%b %d, %Y",                 # Jun 15, 2024
        "%B %d %Y",                  # June 15 2024
        "%b %d %Y",                  # Jun 15 2024
        "%d %B %Y",                  # 15 June 2024
        "%d %b %Y",                  # 15 Jun 2024
        "%m/%d/%Y",                  # 06/15/2024
        "%m/%d/%y",                  # 06/15/24
        "%Y/%m/%d",                  # 2024/06/15
        "%d-%m-%Y",                  # 15-06-2024
        "%B %d, %Y, %I:%M %p",      # June 15, 2024, 3:30 PM
    ]

    for fmt in formats:
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt
        except ValueError:
            continue

    # 最后尝试用正则提取 YYYY-MM-DD 或 MM/DD/YYYY
    m = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', date_str)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass

    m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{4})', date_str)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            pass

    logger.debug(f"[Fetcher] 无法解析日期: {date_str}")
    return None


def _is_blocked(html: str) -> bool:
    """检查页面是否为反爬阻挡页（Cloudflare/PerimeterX/DataDome）。"""
    if not html:
        return True
    html_lower = html.lower()
    # Cloudflare challenge
    if "just a moment" in html_lower and "challenge" in html_lower:
        return True
    if "cf-browser-verification" in html_lower:
        return True
    # PerimeterX
    if "px-captcha" in html_lower or "_px" in html_lower:
        return True
    # Generic access denied
    if html_lower.startswith("<html") and len(html) < 10000:
        if "access denied" in html_lower:
            return True
        if "403 forbidden" in html_lower:
            return True
    return False


def _extract_date_from_text(text: str) -> str:
    """从文本中提取日期（如 'Published on: May 21 2026' 或 'June 15, 2024'）。"""
    patterns = [
        r'(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|'
        r'Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|'
        r'Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(\d{4})',
        r'(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|'
        r'Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|'
        r'Nov(?:ember)?|Dec(?:ember)?),?\s+(\d{4})',
        r'(\d{4})-(\d{1,2})-(\d{1,2})',
    ]
    import re
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            groups = m.groups()
            if len(groups) == 3 and groups[0].isdigit() and len(groups[0]) == 4:
                # YYYY-MM-DD format
                return f"{groups[0]}-{groups[1]}-{groups[2]}"
            elif len(groups) == 3:
                # Month DD YYYY or DD Month YYYY
                month_str = groups[0] if not groups[0].isdigit() else groups[1]
                day = groups[1] if not groups[0].isdigit() else groups[0]
                year = groups[2]
                try:
                    month = _parse_month(month_str)
                    return f"{year}-{month:02d}-{day.zfill(2)}"
                except ValueError:
                    continue
    return ""


def _parse_month(month_str: str) -> int:
    """解析英文月份缩写/全称，返回月份数字。"""
    month_map = {
        "jan": 1, "january": 1,
        "feb": 2, "february": 2,
        "mar": 3, "march": 3,
        "apr": 4, "april": 4,
        "may": 5,
        "jun": 6, "june": 6,
        "jul": 7, "july": 7,
        "aug": 8, "august": 8,
        "sep": 9, "september": 9,
        "oct": 10, "october": 10,
        "nov": 11, "november": 11,
        "dec": 12, "december": 12,
    }
    return month_map[month_str.lower()]


def _extract_date_from_url(url: str) -> str:
    """从URL尝试提取日期（如 /2024/06/15/ 或 /2024-06-15/）。"""
    patterns = [
        r'/(\d{4})/(\d{1,2})/(\d{1,2})/',
        r'/(\d{4})-(\d{1,2})-(\d{1,2})/',
        r'/(\d{4})/(\d{1,2})/(\d{1,2})$',
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"
    return ""


def _extract_domain(url: str) -> str:
    """
    从URL中提取裸域名（去掉协议、www、路径和查询参数）。
    https://www.genomeweb.com/ → genomeweb.com
    """
    # 去掉协议
    domain = re.sub(r'^https?://', '', url)
    # 去掉路径、查询参数、片段
    domain = domain.split('/')[0].split('?')[0].split('#')[0]
    # 去掉端口
    domain = domain.split(':')[0]
    # 去掉 www. 前缀（Serper free tier 对裸域名更友好）
    domain = re.sub(r'^www\.', '', domain)
    return domain.strip()


def _parse_rss_date(date_str: str) -> Optional[datetime]:
    """
    解析 RSS/Atom 日期格式（RFC 2822 / ISO 8601 等）。
    例如: 'Mon, 09 Jun 2026 12:00:00 GMT', '2026-06-09T12:00:00Z'
    """
    if not date_str:
        return None

    date_str = date_str.strip()

    # RFC 2822 格式族（RSS pubDate 标准）
    rfc2822_formats = [
        "%a, %d %b %Y %H:%M:%S %z",    # Mon, 09 Jun 2026 12:00:00 +0000
        "%a, %d %b %Y %H:%M:%S %Z",    # Mon, 09 Jun 2026 12:00:00 GMT
        "%a, %d %b %Y %H:%M:%S",        # 无时区
        "%a, %d %B %Y %H:%M:%S %z",    # 全拼月份
        "%d %b %Y %H:%M:%S %z",         # 无星期
        "%d %b %Y %H:%M:%S %Z",
    ]
    for fmt in rfc2822_formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    # ISO 8601（Atom published/updated 标准）
    iso_formats = [
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",           # 无时区
        "%Y-%m-%dT%H:%M:%S.%f%z",      # 带毫秒
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M%z",
    ]
    for fmt in iso_formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    # 最终回退到通用解析
    return _parse_date(date_str)


def _strip_html_tags(html_text: str) -> str:
    """
    移除 HTML 标签，返回纯文本。
    RSS <description> 字段经常包含 HTML 格式的摘要。
    """
    if not html_text:
        return ""

    # 先解码 HTML 实体，让 BS4 能识别真正的标签
    decoded = html_unescape(html_text)

    # 用 BeautifulSoup 解析去掉标签
    try:
        soup = BeautifulSoup(decoded, "lxml")
        text = soup.get_text(" ", strip=True)
    except Exception:
        # BS 解析失败时用正则粗暴去标签
        text = re.sub(r'<[^>]+>', ' ', decoded)
        text = re.sub(r'\s+', ' ', text).strip()

    # 再次解转义（BS4 也可能留下部分实体）
    text = html_unescape(text)

    # 合并多余空白
    text = re.sub(r'\s+', ' ', text).strip()
    return text
