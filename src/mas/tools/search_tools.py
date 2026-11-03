"""Agent2 网页检索工具。

负责人：C    类别：[直接用] + [改CAMEL]
参考：
    - CAMEL camel/toolkits/search_toolkit.py 的 SearchToolkit
      （search_duckduckgo / search_wiki / search_baidu / search_bing）
    - CAMEL camel/toolkits/web_fetch_toolkit.py 的 WebFetchToolkit
"""
from __future__ import annotations

from ..core.toolkit import MasToolkit


class SearchTools(MasToolkit):
    TOOL_METHODS = ("web_search", "fetch_page")

    def web_search(self, query: str, k: int = 5) -> list[dict]:
        """联网搜索，返回 [{title, url, snippet}]。

        Args:
            query: 搜索关键词。
            k: 返回结果数量。
        """
        from camel.toolkits import SearchToolkit

        raw = SearchToolkit().search_duckduckgo(query, number_of_result_pages=k)
        # TODO(C, 第 1 周)：统一字段为 {title, url, snippet}；按 URL 去重；
        #   失败时返回 [{"error": ...}]；把查询写入 episode（self.rt.memory）
        return raw

    def fetch_page(self, url: str, max_chars: int = 4000) -> str:
        """抓取网页并提取正文。

        Args:
            url: 网页地址。
            max_chars: 返回正文的最大字符数。
        """
        # TODO(C, 第 2 周)：requests + BeautifulSoup 提取正文，截断到 max_chars；
        #   可参考 WebFetchToolkit.web_fetch_and_analyze()
        raise NotImplementedError
