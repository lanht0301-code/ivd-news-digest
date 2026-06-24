"""
数据源定义模块 — 每个数据源的URL模板、CSS选择器、抓取规则。
"""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class SectionConfig:
    """单个板块的抓取配置"""
    name: str
    url: str
    article_selector: str = "article"
    title_selector: str = "h2 a, h3 a"
    link_selector: str = "h2 a, h3 a"
    date_selector: str = "time, .date, .posted-date"
    summary_selector: str = ".field--name-body, .teaser-text, .node__content"
    # 详情页选择器（用于抓取正文）
    content_selector: str = (
        ".field--name-body p, "
        ".node__content p, "
        ".article-content p, "
        ".article__body p, "
        ".post-content p"
    )
    meta_description_selector: str = "meta[name='description']"


@dataclass
class SourceConfig:
    """单个数据源的完整配置"""
    key: str
    name: str
    base_url: str
    source_type: str = "html"
    enabled: bool = True
    sections: List[SectionConfig] = field(default_factory=list)
    rss_url: str = ""          # RSS/Atom feed URL
    rss_fallback: bool = True  # RSS失败时是否回退到HTML section抓取
    search_queries: List[str] = field(default_factory=list)  # DDG搜索词列表

    @classmethod
    def from_yaml(cls, key: str, data: dict) -> "SourceConfig":
        """从YAML字典构建SourceConfig"""
        sections = []
        for sec_data in data.get("sections", []):
            sections.append(SectionConfig(**sec_data))

        return cls(
            key=key,
            name=data.get("name", key),
            base_url=data.get("base_url", ""),
            source_type=data.get("type", "html"),
            enabled=data.get("enabled", True),
            sections=sections,
            rss_url=data.get("rss_url", ""),
            rss_fallback=data.get("rss_fallback", True),
            search_queries=data.get("search_queries", []),
        )


def load_sources_from_config(config: dict) -> List[SourceConfig]:
    """
    从config.yaml解析的字典中加载所有启用的数据源。
    返回 SourceConfig 列表。
    """
    sources = []
    for key, data in config.get("sources", {}).items():
        if not data.get("enabled", False):
            continue
        source = SourceConfig.from_yaml(key, data)
        sources.append(source)
    return sources


def load_all_source_configs(config: dict) -> List[SourceConfig]:
    """
    加载所有数据源（包含未启用的），用于完整性检查。
    """
    sources = []
    for key, data in config.get("sources", {}).items():
        source = SourceConfig.from_yaml(key, data)
        sources.append(source)
    return sources
