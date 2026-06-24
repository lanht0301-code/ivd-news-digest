"""
格式化输出模块 — 将翻译分析结果拼接成Markdown和Word格式的周报。
"""

import os
import logging
from datetime import datetime
from typing import List, Optional

from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH

logger = logging.getLogger(__name__)


class Formatter:
    """周报格式化输出器"""

    def __init__(self, output_dir: str = "./output"):
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)

    # ============================================================
    # Markdown 输出
    # ============================================================

    def to_markdown(
        self,
        entries: List[str],
        week_start: datetime,
        week_end: datetime,
        stats: Optional[dict] = None,
    ) -> str:
        """
        将分析条目拼接为Markdown格式的周报。
        格式严格遵循规格：
            三、国际部分
            【1】公司名：核心事件概括
            X月X日，{分析段落}
            详情链接：
            {URL}

            【2】...
        """
        lines = ["三、国际部分", ""]

        for i, entry in enumerate(entries, 1):
            lines.append(entry)
            lines.append("")  # 空行分隔

        # 底部统计
        if stats:
            lines.append("---")
            lines.append(f"*统计: 抓取 {stats.get('fetched', '?')} 条 → "
                         f"日期过滤后 {stats.get('after_date', '?')} 条 → "
                         f"关键词过滤后 {stats.get('after_relevance', '?')} 条 → "
                         f"排除国内后 {stats.get('after_exclusion', '?')} 条 → "
                         f"去重后 {stats.get('after_dedup', '?')} 条*")
            lines.append("")

        return "\n".join(lines)

    def save_markdown(
        self,
        entries: List[str],
        week_start: datetime,
        week_end: datetime,
        stats: Optional[dict] = None,
    ) -> str:
        """
        保存Markdown文件，返回文件路径。
        文件名格式: 国际IVD周报_YYYY-MM-DD_YYYY-MM-DD.md
        """
        md_content = self.to_markdown(entries, week_start, week_end, stats)

        filename = (
            f"国际IVD周报_"
            f"{week_start.strftime('%Y%m%d')}_"
            f"{week_end.strftime('%Y%m%d')}.md"
        )
        filepath = os.path.join(self.output_dir, filename)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(md_content)

        logger.info(f"[Formatter] Markdown已保存: {filepath}")
        return filepath

    # ============================================================
    # Word 输出
    # ============================================================

    def to_docx(
        self,
        entries: List[str],
        week_start: datetime,
        week_end: datetime,
        stats: Optional[dict] = None,
    ) -> Document:
        """生成python-docx Document对象。"""
        doc = Document()

        # 页面设置
        section = doc.sections[0]
        section.page_width = Inches(8.27)   # A4
        section.page_height = Inches(11.69)

        # --- 标题 ---
        title_para = doc.add_paragraph()
        title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        title_run = title_para.add_run(
            f"国际IVD/NGS行业动态周报 "
            f"({week_start.strftime('%Y.%m.%d')} - {week_end.strftime('%Y.%m.%d')})"
        )
        title_run.font.size = Pt(16)
        title_run.bold = True

        doc.add_paragraph()  # 空行

        # --- 国际部分 ---
        section_header = doc.add_paragraph()
        section_header_run = section_header.add_run("三、国际部分")
        section_header_run.font.size = Pt(14)
        section_header_run.bold = True

        for entry_text in entries:
            # 解析每条目
            doc.add_paragraph()
            self._add_entry_to_doc(doc, entry_text)

        # --- 统计 ---
        if stats:
            doc.add_paragraph()
            stats_para = doc.add_paragraph()
            stats_run = stats_para.add_run(
                f"[统计] 抓取 {stats.get('fetched', '?')} 条 → "
                f"日期 {stats.get('after_date', '?')} 条 → "
                f"关键词 {stats.get('after_relevance', '?')} 条 → "
                f"排除国内 {stats.get('after_exclusion', '?')} 条 → "
                f"最终 {stats.get('after_dedup', '?')} 条"
            )
            stats_run.font.size = Pt(9)
            stats_run.font.color.rgb = RGBColor(128, 128, 128)

        return doc

    def save_docx(
        self,
        entries: List[str],
        week_start: datetime,
        week_end: datetime,
        stats: Optional[dict] = None,
    ) -> str:
        """
        保存Word文件，返回文件路径。
        文件名格式: 国际IVD周报_YYYY-MM-DD_YYYY-MM-DD.docx
        """
        doc = self.to_docx(entries, week_start, week_end, stats)

        filename = (
            f"国际IVD周报_"
            f"{week_start.strftime('%Y%m%d')}_"
            f"{week_end.strftime('%Y%m%d')}.docx"
        )
        filepath = os.path.join(self.output_dir, filename)
        doc.save(filepath)

        logger.info(f"[Formatter] Word已保存: {filepath}")
        return filepath

    # ============================================================
    # 辅助
    # ============================================================

    def _add_entry_to_doc(self, doc: Document, entry_text: str):
        """将单条条目解析并添加到Word文档。"""
        lines = entry_text.strip().split("\n")
        for li, line in enumerate(lines):
            para = doc.add_paragraph()
            line = line.strip()
            if not line:
                continue

            if line.startswith("【") and ("】" in line):
                # 标题行 — 加粗
                run = para.add_run(line)
                run.bold = True
                run.font.size = Pt(11)
            elif line.startswith("详情链接"):
                # 链接行 — 小字蓝色
                run = para.add_run(line)
                run.font.size = Pt(9)
                run.font.color.rgb = RGBColor(0, 0, 200)
            else:
                # 正文
                run = para.add_run(line)
                run.font.size = Pt(10.5)


def print_entries(entries: List[str]):
    """在终端打印所有条目预览。"""
    print("\n" + "=" * 60)
    for entry in entries:
        # 只打印前200字作为预览，安全处理 Unicode
        preview = entry[:300]
        if len(entry) > 300:
            preview += "\n    ..."
        try:
            print(preview)
        except UnicodeEncodeError:
            # GBK terminal fallback: replace unprintable chars
            print(preview.encode("gbk", errors="replace").decode("gbk"))
        print("-" * 40)
    print("=" * 60)
