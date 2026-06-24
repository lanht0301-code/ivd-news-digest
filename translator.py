"""
翻译+分析模块 — 将英文新闻发送给DeepSeek，生成中文行业分析。
每条新闻独立调用一次API。
"""

import logging
from typing import List, Optional
from datetime import datetime

from openai import OpenAI

from fetcher import NewsItem

logger = logging.getLogger(__name__)


# ============================================================
# DeepSeek 客户端
# ============================================================

class Translator:
    """DeepSeek翻译+行业分析生成器"""

    def __init__(self, config: dict):
        brain = config.get("brain", {})
        self.base_url = brain.get("base_url", "https://api.deepseek.com")
        self.api_key = brain.get("api_key", "YOUR_API_KEY_HERE")
        self.model = brain.get("model", "deepseek-chat")
        self.max_tokens = brain.get("max_tokens", 2048)
        self.temperature = brain.get("temperature", 0.3)
        self.system_prompt = brain.get("system_prompt", "")

        # 初始化 OpenAI 兼容客户端
        if self.api_key and self.api_key != "YOUR_API_KEY_HERE":
            self.client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
            )
        else:
            self.client = None
            logger.warning(
                "[Translator] API Key 未配置，将使用模拟模式（直接返回原文摘要）。"
                '请在 config.yaml 的 brain.api_key 填入 DeepSeek API Key。'
            )

    # ============================================================
    # 核心方法
    # ============================================================

    def translate_item(self, item: NewsItem, index: int) -> str:
        """
        翻译单条新闻并生成中文行业分析。
        返回格式：
            【{index}】{公司名}：{事件概括}
            {月}月{日}日，{分析段落}

        如果API未配置，返回模拟格式（英文摘要 + 提示）。
        """
        body_text = item.get_body_text()

        # 如果没有任何文本内容，用标题
        if not body_text.strip():
            body_text = item.title

        # 构建用户消息
        user_message = self._build_user_message(item, body_text)

        if self.client is None:
            # --- 模拟模式：API Key 未配置 ---
            return self._mock_translate(item, index, body_text)

        # --- 真实API调用 ---
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": self.system_prompt},
                    {"role": "user", "content": user_message},
                ],
                max_tokens=self.max_tokens,
                temperature=self.temperature,
            )
            api_result = response.choices[0].message.content.strip()
        except Exception as e:
            logger.error(f"[Translator] API调用失败: {e}")
            return self._mock_translate(item, index, body_text)

        # ---- 处理模型输出：强制统一序号和标题 ----
        # 模型可能输出【1】或【序号】开头的标题行，一律去掉
        # 由代码统一生成正确的【{index}】{item.title} 标题行
        import re as _re
        api_result = _re.sub(r'^【[^】]*】[^\n]*\n?', '', api_result).strip()

        # 拼接：正确的序号标题 + 模型摘要正文 + 原文链接
        header = f"【{index}】{item.title}"
        api_result = f"{header}\n{api_result}\n原文链接：\n{item.url}"

        return api_result

    def translate_all(self, items: List[NewsItem]) -> List[str]:
        """
        逐条翻译+分析，返回中文分析段落列表（按序号排列）。
        """
        results: List[str] = []
        for i, item in enumerate(items, start=1):
            logger.info(f"[Translator] 处理 [{i}/{len(items)}]: {item.title[:60]}")
            result = self.translate_item(item, i)
            results.append(result)
        return results

    # ============================================================
    # 辅助
    # ============================================================

    def _build_user_message(self, item: NewsItem, body_text: str) -> str:
        """构建发送给DeepSeek的用户消息。提供元数据和正文，规则由system_prompt控制。"""
        # 日期信息
        date_str = ""
        if item.publish_date:
            date_str = item.publish_date.strftime("%Y年%m月%d日")

        lines = [
            f"来源：{item.source}",
            f"标题：{item.title}",
        ]
        if date_str:
            lines.append(f"发布日期：{date_str}")

        lines += [
            "",
            "--- 新闻正文 ---",
            body_text[:4000],
            "---",
            "",
            "请根据以上新闻正文，按 system prompt 的要求撰写中文新闻摘要。",
        ]
        return "\n".join(lines)

    def _prepend_header(self, item: NewsItem, index: int, text: str) -> str:
        """当API返回缺少标题行时，自动补上。"""
        header = f"【{index}】{item.title}"
        return f"{header}\n{text}"

    def _mock_translate(self, item: NewsItem, index: int, body_text: str) -> str:
        """
        模拟翻译（API未配置时使用）。
        生成一个占位格式，方便用户预览结构和流程。
        """
        date_str = ""
        if item.publish_date:
            date_str = f"{item.publish_date.month}月{item.publish_date.day}日"
        else:
            date_str = "(日期未知)"

        # 截取前300字作为模拟摘要
        preview = body_text[:300].strip()
        if not preview:
            preview = item.title

        mock_analysis = (
            f"【{index}】{item.title}\n"
            f"{date_str}，[模拟摘要] {preview}..."
            f"\n原文链接：\n{item.url}"
        )
        return mock_analysis

    def is_configured(self) -> bool:
        """检查API Key是否已配置。"""
        return self.client is not None


# ============================================================
# 日期格式辅助
# ============================================================

def format_chinese_date(dt: datetime) -> str:
    """将datetime转为中文日期格式，如 '6月15日'"""
    return f"{dt.month}月{dt.day}日"


def extract_company_from_title(title: str) -> str:
    """
    尝试从标题中提取公司名。
    简单启发式：取冒号或连字符前的部分，或取前几个单词。
    """
    for sep in [":", "–", "—", "-", "|"]:
        if sep in title:
            return title.split(sep)[0].strip()
    # 回退：取前6个单词
    words = title.split()
    company = " ".join(words[:6])
    if len(company) > 60:
        company = company[:57] + "..."
    return company
