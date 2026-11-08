"""Standalone search and page retrieval for the Pegasus project's Agent2."""

from .search import WebSearchAgent, web_search

__all__ = ["WebSearchAgent", "web_search", "RetrievalAgent", "retrieve_pages", "fetch_page", "ResearchAgent", "research"]


def __getattr__(name):
    # Keep search-only use independent of the optional page parser import.
    if name in {"RetrievalAgent", "retrieve_pages"}:
        from .retrieval import RetrievalAgent, retrieve_pages
        return {"RetrievalAgent": RetrievalAgent, "retrieve_pages": retrieve_pages}[name]
    if name == "fetch_page":
        from .pages import fetch_page
        return fetch_page
    if name in {"ResearchAgent", "research"}:
        from .research import ResearchAgent, research
        return {"ResearchAgent": ResearchAgent, "research": research}[name]
    raise AttributeError(name)
