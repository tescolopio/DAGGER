"""File-based LangGraph entry point sharing the canonical DAGGER workflow.

The importable module remains dagger.graph (graph.py), which also owns the
Studio runtime. Loading this file by path must not create another runtime.
"""

from dagger.graph import build_graph, graph

__all__ = ["build_graph", "graph"]
