#!/usr/bin/env python3
"""
国际IVD/NGS行业动态收集智能体 — 主入口
=========================================
串联全流程：抓取 → 日期过滤 → 内容质量过滤 → 去重 → DeepSeek翻译分析 → 格式化输出

用法:
    python main.py                          # 默认收集上周（周一至周日）
    python main.py --start 2024-06-01 --end 2024-06-07  # 指定日期范围
    python main.py --dry-run                # 仅抓取+过滤，不调用API翻译
    python main.py --source genomeweb       # 指定数据源
"""

import argparse
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from sources import load_sources_from_config
from fetcher import Fetcher, NewsItem
from filter import Filter
from translator import Translator
from formatter import Formatter, print_entries

# ============================================================
# 日志
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            Path(__file__).parent / "run.log",
            mode="a",
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("main")


# ============================================================
# 配置加载
# ============================================================

def load_config(config_path: str = "config.yaml") -> dict:
    """加载YAML配置文件。"""
    path = Path(__file__).parent / config_path
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    logger.info(f"[Config] 已加载: {path}")
    return config


# ============================================================
# 日期工具
# ============================================================

def get_default_week_range() -> tuple:
    """
    获取默认报告周：上周一至上周日。
    例如：今天是周二，则返回上周一至上周日。
    """
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    # 本周一
    this_monday = today - timedelta(days=today.weekday())
    # 上周一
    last_monday = this_monday - timedelta(days=7)
    # 上周日
    last_sunday = last_monday + timedelta(days=6)
    last_sunday = last_sunday.replace(hour=23, minute=59, second=59)

    return last_monday, last_sunday


def parse_date_str(date_str: str) -> datetime:
    """解析命令行传入的日期字符串 (YYYY-MM-DD)。"""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期格式错误: {date_str}，应为 YYYY-MM-DD")


# ============================================================
# 主流程
# ============================================================

def run_pipeline(
    config: dict,
    start_date: datetime,
    end_date: datetime,
    dry_run: bool = False,
    source_filter: str = None,
):
    """
    执行完整管线：
    1. 加载数据源
    2. 抓取
    3. 过滤链
    4. 翻译+分析
    5. 格式化输出
    """
    stats = {}

    # ---- Step 1: 加载数据源 ----
    sources = load_sources_from_config(config)
    if source_filter:
        sources = [s for s in sources if s.key == source_filter]
        if not sources:
            logger.error(f"未找到数据源: {source_filter}")
            return
    logger.info(f"[Main] 启用数据源 ({len(sources)}): "
                f"{', '.join(s.key for s in sources)}")

    # ---- Step 2: 抓取 ----
    logger.info(
        f"[Main] 报告周期: {start_date.strftime('%Y-%m-%d')} "
        f"~ {end_date.strftime('%Y-%m-%d')}"
    )

    fetcher = Fetcher(config)
    all_items: List[NewsItem] = []

    for source in sources:
        items = fetcher.fetch_source(source)
        all_items.extend(items)

    logger.info(f"[Main] 抓取总计: {len(all_items)} 条")
    stats["fetched"] = len(all_items)

    if not all_items:
        logger.warning("[Main] 未抓取到任何新闻，流程结束。")
        return

    # ---- Step 3: 抓取正文 + 精确日期（必须在过滤前） ----
    # 因为很多网站的列表页没有日期，日期在详情页，必须先抓详情再过滤
    logger.info("[Main] 抓取文章详情（正文+日期）...")
    all_items = fetcher.enrich_content(all_items)

    # ---- Step 4: 过滤链（日期 → 关键词 → 排除国内 → 去重） ----
    flt = Filter(config)
    filter_result = flt.apply_all(all_items, start_date, end_date)
    items_passed: List[NewsItem] = filter_result["passed"]
    stats.update(filter_result["stats"])

    logger.info(f"[Main] 过滤后: {len(items_passed)} 条")

    if not items_passed:
        logger.warning("[Main] 过滤后无可用新闻，流程结束。")
        return

    # ---- Step 5: 按发布日期排序 ----
    def _sort_key(item):
        dt = item.publish_date
        if dt is None:
            return datetime.min
        # 如果带时区信息，先转为 naive 再比较
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    items_passed.sort(key=_sort_key)

    # ---- Step 6: 翻译+分析 ----
    if dry_run:
        logger.info("[Main] Dry-run 模式：跳过翻译，直接输出原文摘要。")

    translator = Translator(config)
    entries = translator.translate_all(items_passed)

    if not entries:
        logger.warning("[Main] 翻译结果为空。")
        return

    # ---- Step 7: 格式化输出 ----
    output_dir = str(Path(__file__).parent / "output")
    formatter = Formatter(output_dir)

    # Markdown
    md_path = formatter.save_markdown(entries, start_date, end_date, stats)
    print(f"\n[OK] Markdown saved: {md_path}")

    # Word
    try:
        docx_path = formatter.save_docx(entries, start_date, end_date, stats)
        print(f"[OK] Word saved: {docx_path}")
    except Exception as e:
        logger.warning(f"[Main] Word生成失败: {e}")

    # 终端预览
    print_entries(entries)

    # ---- Step 8: 最终统计 ----
    print("\n" + "=" * 60)
    print("  统计报告")
    print("=" * 60)
    print(f"  抓取:     {stats['fetched']:>4} 条")
    print(f"  日期过滤: {stats['after_date']:>4} 条 "
          f"(排除 {stats['rejected_date']} 条)")
    print(f"  内容质量: {stats.get('after_quality','?'):>4} 条 "
          f"(排除 {stats.get('rejected_quality','?')} 条)")
    print(f"  关键词:   {stats['after_relevance']:>4} 条 "
          f"(排除 {stats['rejected_relevance']} 条)")
    print(f"  排除国内: {stats['after_exclusion']:>4} 条 "
          f"(排除 {stats['rejected_exclusion']} 条)")
    print(f"  去重后:   {stats['after_dedup']:>4} 条")
    print(f"  ---")
    print(f"  最终输出: {len(entries):>4} 条")
    if not translator.is_configured():
        print(f"\n  ⚠ DeepSeek API Key 未配置，输出为模拟格式。")
        print(f"  请在 config.yaml → brain.api_key 填入 API Key。")
    print("=" * 60)
    print(f"\n输出目录: {output_dir}")

    return entries


# ============================================================
# CLI 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="国际IVD/NGS行业动态收集智能体 — 每周自动收集并生成中文周报"
    )
    parser.add_argument(
        "--start", type=parse_date_str,
        help="起始日期 (YYYY-MM-DD)，默认上周一",
    )
    parser.add_argument(
        "--end", type=parse_date_str,
        help="结束日期 (YYYY-MM-DD)，默认上周日",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="仅抓取+过滤，不调用翻译API",
    )
    parser.add_argument(
        "--source", type=str, default=None,
        help="指定数据源key (如 genomeweb, dx360)，默认全部启用的源",
    )
    parser.add_argument(
        "--config", type=str, default="config.yaml",
        help="配置文件路径，默认 config.yaml",
    )

    args = parser.parse_args()

    # 日期范围
    if args.start and args.end:
        start_date = args.start.replace(hour=0, minute=0, second=0)
        end_date = args.end.replace(hour=23, minute=59, second=59)
    elif args.start or args.end:
        print("错误: --start 和 --end 必须同时提供")
        sys.exit(1)
    else:
        start_date, end_date = get_default_week_range()

    # 加载配置
    config = load_config(args.config)

    # 执行
    run_pipeline(
        config=config,
        start_date=start_date,
        end_date=end_date,
        dry_run=args.dry_run,
        source_filter=args.source,
    )


if __name__ == "__main__":
    main()
