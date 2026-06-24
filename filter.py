"""
过滤模块 — 日期过滤 + 关键词相关性 + 中国企业智能排除 + 去重。
这是整个工具最核心的过滤链。
"""

import logging
import re
from datetime import datetime, timedelta
from typing import List, Tuple, Set, Optional, Dict
from difflib import SequenceMatcher

from fetcher import NewsItem

logger = logging.getLogger(__name__)


class Filter:
    """新闻条目过滤器集合"""

    def __init__(self, config: dict):
        self.keywords: List[str] = config.get("keywords", [])
        self.date_config = config.get("date", {})
        self.dedup_config = config.get("dedup", {})

        # ---- 解析新的 exclude_keywords 结构 ----
        excl_cfg: Dict = config.get("exclude_keywords", {})

        # 支持旧格式（扁平列表）兼容
        if isinstance(excl_cfg, list):
            self.domestic_only: List[str] = []
            self.chinese_companies: List[str] = excl_cfg
            self.international_keywords: List[str] = []
            self._smart_mode = False
        else:
            self.domestic_only: List[str] = excl_cfg.get("domestic_only", [])
            self.chinese_companies: List[str] = excl_cfg.get("chinese_companies", [])
            self.international_keywords: List[str] = excl_cfg.get("international_keywords", [])
            self._smart_mode = True

        # 编译关键词正则（不区分大小写）
        self.kw_pattern = self._build_pattern(self.keywords)
        self.domestic_pattern = self._build_pattern(self.domestic_only)
        self.company_pattern = self._build_pattern(self.chinese_companies)
        self.international_pattern = self._build_pattern(self.international_keywords)

    # ============================================================
    # 过滤器 1：严格日期过滤
    # ============================================================

    def by_date(
        self, items: List[NewsItem], start_date: datetime, end_date: datetime
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """
        严格日期过滤：只保留 [start_date, end_date] 范围内发布的新闻。
        DuckDuckGo 搜索结果无日期（section="ddg"）直接放行 —
        搜索引擎的 timelimit 参数已约束时间窗口。
        返回 (通过列表, 被过滤列表)。
        """
        passed: List[NewsItem] = []
        rejected: List[NewsItem] = []

        # 规范化到日期（去掉时分秒）
        start_day = start_date.replace(hour=0, minute=0, second=0, microsecond=0)
        end_day = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)

        for item in items:
            if not item.publish_date:
                # Serper 返回相对日期（用 _parse_relative_date 解析），
                # DDG 无日期字段但 timelimit 约束了时间窗口。
                # 仅当 date_raw 也为空且来自搜索源时才放行。
                if item.section in ("serper", "ddg") and not item.date_raw:
                    passed.append(item)
                else:
                    logger.info(
                        f"[Filter/Date] 日期无法解析（raw='{item.date_raw}'), "
                        f"丢弃: {item.title[:60]}"
                    )
                    rejected.append(item)
                continue

            # 处理时区：如果 publish_date 带时区信息，先转为 naive 再比较
            pub_dt = item.publish_date
            if pub_dt.tzinfo is not None:
                pub_dt = pub_dt.replace(tzinfo=None)

            if start_day <= pub_dt <= end_day:
                passed.append(item)
            else:
                day_str = item.publish_date.strftime('%Y-%m-%d')
                range_str = (
                    f"{start_day.strftime('%Y-%m-%d')} ~ "
                    f"{end_day.strftime('%Y-%m-%d')}"
                )
                logger.info(
                    f"[Filter/Date] 日期 {day_str} 不在 [{range_str}]，"
                    f"丢弃: {item.title[:60]}"
                )
                rejected.append(item)

        logger.info(
            f"[Filter/Date] 通过: {len(passed)}条, 过滤: {len(rejected)}条"
        )
        return passed, rejected

    # ============================================================
    # 过滤器 2：非新闻内容过滤（招聘/电子书/白皮书/网络研讨会）
    # ============================================================

    # 非新闻标题模式
    JUNK_TITLE_PATTERNS = re.compile(
        r'\b(job\b|careers?\b|hiring\b|we are hiring|now hiring|employment|recruit)'
        r'|\b(whitepaper|white paper|ebook|e-book|free ebook|download)'
        r'|\b(webinar|register now|on-demand|virtual event|live demo|request a demo)'
        r'|\b(sponsor|advertisement|press release distribution)'
        # 常见招聘职位头衔（后跟 "|" 或逗号是典型 job board 格式）
        r'|\b(software engineer|bioinformatics (scientist|engineer|analyst)|'
        r'research associate|clinical lab (director|scientist|technologist)|'
        r'field application scientist|molecular (biologist|technologist)|'
        r'product manager.*\|)',
        re.IGNORECASE,
    )
    # 招聘/商业推广信号词（用于扫标题+摘要）
    JOB_SIGNAL_PATTERNS = re.compile(
        r'\b(qualifications|responsibilities|salary range|'
        r'full.time|part.time|remote.*position|hybrid.*position|'
        r'how to apply|apply now|apply here|'
        r'we offer|benefits include|competitive salary)',
        re.IGNORECASE,
    )
    # 标题以 "XYZ Report" 结尾且无实质新闻内容
    JUNK_REPORT_PATTERN = re.compile(
        r'research report|market report|industry report|buyers guide|guide 20\d{2}',
        re.IGNORECASE,
    )

    def by_quality(
        self, items: List[NewsItem]
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """
        排除非新闻内容：招聘、电子书/白皮书推广、网络研讨会、赞助内容。
        返回 (通过列表, 被过滤列表)。
        """
        passed: List[NewsItem] = []
        rejected: List[NewsItem] = []

        for item in items:
            title = item.title
            # 标题+摘要合并检查（招聘帖的标题可能不直接含 "job"，但摘要会暴露）
            full_text = f"{title}\n{item.summary}"

            # 1. 标题显式匹配非新闻模式
            if self.JUNK_TITLE_PATTERNS.search(title):
                match = self.JUNK_TITLE_PATTERNS.search(title)
                logger.info(
                    f"[Filter/Quality] 非新闻（'{match.group()}'），"
                    f"丢弃: {title[:60]}"
                )
                rejected.append(item)
                continue

            # 2. Serper snippet 过短或空泛（< 80 字符）→ 无分析价值
            snippet_text = item.summary.strip()
            if item.section == "serper" and len(snippet_text) < 80:
                logger.info(
                    f"[Filter/Quality] 搜索片段过短({len(snippet_text)}字)，"
                    f"丢弃: {title[:60]}"
                )
                rejected.append(item)
                continue

            # 4. 行业报告/买家指南
            if self.JUNK_REPORT_PATTERN.search(title):
                logger.info(
                    f"[Filter/Quality] 行业报告/买家指南，"
                    f"丢弃: {title[:60]}"
                )
                rejected.append(item)
                continue

            # 3. 摘要中含招聘信号词（qualifications/salary/apply 等）
            if self.JOB_SIGNAL_PATTERNS.search(full_text):
                match = self.JOB_SIGNAL_PATTERNS.search(full_text)
                logger.info(
                    f"[Filter/Quality] 招聘帖（摘要命中 '{match.group()}'），"
                    f"丢弃: {title[:60]}"
                )
                rejected.append(item)
                continue

            passed.append(item)

        logger.info(
            f"[Filter/Quality] 通过: {len(passed)}条, 过滤: {len(rejected)}条"
        )
        return passed, rejected

    # ============================================================
    # 过滤器 3：关键词相关性过滤
    # ============================================================

    def by_relevance(
        self, items: List[NewsItem]
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """
        关键词相关性过滤：标题或正文必须命中至少1个关键词。
        返回 (通过列表, 被过滤列表)。
        """
        if not self.keywords:
            return items, []

        passed: List[NewsItem] = []
        rejected: List[NewsItem] = []

        for item in items:
            search_text = f"{item.title}\n{item.summary}\n{item.content}"
            if self.kw_pattern.search(search_text):
                passed.append(item)
            else:
                logger.info(f"[Filter/Relevance] 无关键词匹配，丢弃: {item.title[:60]}")
                rejected.append(item)

        logger.info(
            f"[Filter/Relevance] 通过: {len(passed)}条, 过滤: {len(rejected)}条"
        )
        return passed, rejected

    # ============================================================
    # 过滤器 3：中国企业智能过滤
    # ============================================================

    def by_exclusion(
        self, items: List[NewsItem]
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """
        智能中国企业新闻过滤：
          - 命中 domestic_only 关键词 → 排除（纯国内市场）
          - 命中 chinese_companies + international_keywords → 保留（出海动态）
          - 命中 chinese_companies 但无 international → 排除（纯国内）
          - 其他情况 → 保留
        返回 (通过列表, 被过滤列表)。
        """
        if self._smart_mode:
            return self._by_exclusion_smart(items)
        else:
            return self._by_exclusion_legacy(items)

    def _by_exclusion_smart(
        self, items: List[NewsItem]
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """智能三层过滤逻辑。"""
        if not self.chinese_companies and not self.domestic_only:
            return items, []

        passed: List[NewsItem] = []
        rejected: List[NewsItem] = []

        for item in items:
            text = f"{item.title}\n{item.summary}\n{item.content}"

            # ---- 第1层：纯国内关键词 → 直接排除 ----
            if self.domestic_only and self.domestic_pattern.search(text):
                match = self.domestic_pattern.search(text)
                logger.info(
                    f"[Filter/Exclusion] 纯国内动态（命中 '{match.group()}'），"
                    f"排除: {item.title[:60]}"
                )
                rejected.append(item)
                continue

            # ---- 第2层：中国企业名 → 走出海判断 ----
            if self.chinese_companies and self.company_pattern.search(text):
                company_match = self.company_pattern.search(text)

                if self.international_keywords and self.international_pattern.search(text):
                    intl_match = self.international_pattern.search(text)
                    logger.info(
                        f"[Filter/Exclusion] 中国企业出海（'{company_match.group()}'"
                        f" + '{intl_match.group()}'），"
                        f"保留: {item.title[:60]}"
                    )
                    passed.append(item)
                else:
                    logger.info(
                        f"[Filter/Exclusion] 中国企业纯国内（'{company_match.group()}'，"
                        f"无出海关键词），"
                        f"排除: {item.title[:60]}"
                    )
                    rejected.append(item)
                continue

            # ---- 第3层：无中国企业名、无国内关键词 → 保留 ----
            passed.append(item)

        logger.info(
            f"[Filter/Exclusion] 通过: {len(passed)}条, "
            f"过滤: {len(rejected)}条"
            f"（其中中国企业出海保留: "
            f"{sum(1 for i in passed if self.chinese_companies and self.company_pattern.search(f'{i.title} {i.summary} {i.content}'))}"
            f"条）"
        )
        return passed, rejected

    def _by_exclusion_legacy(
        self, items: List[NewsItem]
    ) -> Tuple[List[NewsItem], List[NewsItem]]:
        """旧版一刀切排除逻辑（exclude_keywords 为扁平列表时使用）。"""
        if not self.chinese_companies:
            return items, []

        excl_pattern = self._build_pattern(self.chinese_companies)
        passed: List[NewsItem] = []
        rejected: List[NewsItem] = []

        for item in items:
            search_text = f"{item.title}\n{item.summary}\n{item.content}"
            match = excl_pattern.search(search_text)
            if match:
                logger.info(
                    f"[Filter/Exclusion] 命中排除词 '{match.group()}': {item.title[:60]}"
                )
                rejected.append(item)
            else:
                passed.append(item)

        logger.info(
            f"[Filter/Exclusion] 通过: {len(passed)}条, 过滤: {len(rejected)}条"
        )
        return passed, rejected

    # ============================================================
    # 过滤器 4：标题相似度去重
    # ============================================================

    def deduplicate(
        self, items: List[NewsItem], threshold: float = 0.75
    ) -> List[NewsItem]:
        """
        标题相似度去重：同一事件多个来源只保留最详细的。
        使用 SequenceMatcher 计算标题相似度。
        相似度 >= threshold 的视为重复，保留内容更丰富的。
        """
        if not items:
            return []

        threshold = self.dedup_config.get("threshold", threshold)
        keep_strategy = self.dedup_config.get("keep", "most_detailed")

        n = len(items)
        # 标记已去重的索引
        removed: Set[int] = set()

        for i in range(n):
            if i in removed:
                continue
            for j in range(i + 1, n):
                if j in removed:
                    continue
                # 计算标题相似度
                sim = SequenceMatcher(
                    None,
                    _normalize_title(items[i].title),
                    _normalize_title(items[j].title),
                ).ratio()

                if sim >= threshold:
                    # 保留更详细的
                    winner, loser = _select_winner(items[i], items[j], keep_strategy)
                    if winner is items[i]:
                        removed.add(j)
                        logger.info(
                            f"[Filter/Dedup] 去重: '{items[j].title[:50]}' "
                            f"(相似度 {sim:.2f}) → 保留 '{items[i].title[:50]}'"
                        )
                    else:
                        removed.add(i)
                        logger.info(
                            f"[Filter/Dedup] 去重: '{items[i].title[:50]}' "
                            f"(相似度 {sim:.2f}) → 保留 '{items[j].title[:50]}'"
                        )
                        break  # item[i] 被淘汰，跳出内层循环

        result = [items[i] for i in range(n) if i not in removed]
        logger.info(f"[Filter/Dedup] 去重后: {len(result)}条 (原{len(items)}条)")
        return result

    # ============================================================
    # 联合过滤链
    # ============================================================

    def apply_all(
        self, items: List[NewsItem], start_date: datetime, end_date: datetime
    ) -> dict:
        """
        依次执行所有过滤步骤，返回统计结果。
        返回: {
            "passed": [...],
            "stats": {
                "fetched": int,
                "after_date": int,
                "after_relevance": int,
                "after_exclusion": int,
                "after_dedup": int,
                "rejected_date": int,
                "rejected_relevance": int,
                "rejected_exclusion": int,
            }
        }
        """
        stats = {
            "fetched": len(items),
        }

        # Step 1: 日期过滤
        items, rejected_date = self.by_date(items, start_date, end_date)
        stats["after_date"] = len(items)
        stats["rejected_date"] = len(rejected_date)

        # Step 2: 非新闻内容过滤（招聘/电子书/研讨会）
        items, rejected_quality = self.by_quality(items)
        stats["after_quality"] = len(items)
        stats["rejected_quality"] = len(rejected_quality)

        # Step 3: 关键词相关性
        items, rejected_relevance = self.by_relevance(items)
        stats["after_relevance"] = len(items)
        stats["rejected_relevance"] = len(rejected_relevance)

        # Step 4: 中国企业智能排除
        items, rejected_exclusion = self.by_exclusion(items)
        stats["after_exclusion"] = len(items)
        stats["rejected_exclusion"] = len(rejected_exclusion)

        # Step 5: 去重
        items = self.deduplicate(items)
        stats["after_dedup"] = len(items)

        return {"passed": items, "stats": stats}

    # ============================================================
    # 辅助
    # ============================================================

    @staticmethod
    def _build_pattern(keywords: List[str]) -> re.Pattern:
        escaped = [re.escape(kw) for kw in keywords]
        # 按长度降序排列（优先匹配长词）
        escaped.sort(key=len, reverse=True)
        return re.compile("|".join(escaped), re.IGNORECASE)


def _normalize_title(title: str) -> str:
    """规范化标题，移除特殊字符和多余空格。"""
    t = title.lower().strip()
    t = re.sub(r'[^\w\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    return t.strip()


def _select_winner(a: NewsItem, b: NewsItem, strategy: str) -> Tuple[NewsItem, NewsItem]:
    """
    在两条相似新闻中选择保留哪条。
    返回 (winner, loser)。
    """
    if strategy == "most_detailed":
        len_a = len(a.content or a.summary or "")
        len_b = len(b.content or b.summary or "")
        if len_a >= len_b:
            return a, b
        return b, a
    else:
        # 默认保留第一条
        return a, b
