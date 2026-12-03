#!/usr/bin/env python3
"""Render SEO graph GEXF into interactive HTML for browser viewing."""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

def _missing_dependency(pkg: str, import_name: str | None = None) -> None:
    dep = import_name or pkg
    raise SystemExit(
        f"Missing dependency '{dep}'. Install skill deps with: "
        f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
    )


try:
    import networkx as nx
except ImportError:
    _missing_dependency("networkx")

import build_seo_graph as build
from build_seo_graph import find_repo_root


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render SEO graph as interactive browser HTML using pyvis."
    )
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None, help="Override repository root path")
    parser.add_argument("--date", dest="report_date", default=None, help="Date suffix (YYYY-MM-DD)")
    parser.add_argument("--input-gexf", type=Path, default=None, help="Path to input .gexf file")
    parser.add_argument("--output-html", type=Path, default=None, help="Path to output .html file")
    parser.add_argument("--height", default="900px", help="HTML canvas height")
    parser.add_argument("--width", default="100%", help="HTML canvas width")
    parser.add_argument(
        "--view",
        choices=["clean", "full"],
        default="clean",
        help="Graph detail level: clean=page/internal-link only, full=all node/edge types",
    )
    parser.add_argument(
        "--focus",
        choices=["all", "blog", "compare", "intent", "visual"],
        default="all",
        help="Limit page nodes by type in clean view",
    )
    parser.add_argument(
        "--physics",
        action="store_true",
        help="Enable force physics (disabled by default for a stable view)",
    )
    return parser.parse_args()


def edge_color(relation: str) -> str:
    if relation == "internal_link":
        return "rgba(212,100,74,0.45)"
    if relation == "topical_cluster":
        return "rgba(74,155,127,0.35)"
    if relation == "topical_keyword":
        return "rgba(108,122,137,0.25)"
    if relation == "planned_cluster":
        return "rgba(214,144,0,0.35)"
    if relation == "planned_keyword":
        return "rgba(95,95,95,0.25)"
    if relation == "mentions_entity":
        return "rgba(61,113,188,0.35)"
    if relation == "entity_related":
        return "rgba(94,77,164,0.22)"
    return "rgba(158,158,158,0.2)"


def node_style(attrs: dict[str, str], degree: int) -> tuple[str, str, int]:
    node_type = attrs.get("node_type", "")
    page_type = attrs.get("page_type", "")

    if node_type == "page" and page_type == "blog":
        return "#D4644A", "dot", 18 + min(degree, 12)
    if node_type == "page" and page_type == "compare":
        return "#4A9B7F", "dot", 16 + min(degree, 12)
    if node_type == "page" and page_type == "visual":
        return "#3D71BC", "dot", 16 + min(degree, 12)
    if node_type == "planned_topic":
        return "#D69000", "square", 15 + min(degree, 10)
    if node_type == "cluster":
        return "#2D2A26", "diamond", 14 + min(degree, 10)
    if node_type == "keyword":
        return "#6C7A89", "triangle", 12 + min(degree, 8)
    if node_type == "named_entity":
        return "#3D71BC", "star", 13 + min(degree, 10)
    if node_type == "concept":
        return "#7657A5", "hexagon", 13 + min(degree, 10)
    return "#B0B0B0", "dot", 12 + min(degree, 8)


def tooltip(attrs: dict[str, str]) -> str:
    keys = [
        "node_type", "entity_type", "verification_status", "canonical_owner",
        "page_type", "title", "due_date", "url_path", "file_path", "label",
    ]
    rows = []
    for key in keys:
        value = attrs.get(key)
        if value:
            rows.append(f"<b>{key}</b>: {value}")
    return "<br>".join(rows) if rows else "SEO graph node"


def shorten_label(text: str, limit: int = 46) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "..."


def include_page(attrs: dict[str, str], focus: str) -> bool:
    if attrs.get("node_type") != "page":
        return False
    if focus == "all":
        return True
    return attrs.get("page_type") == focus


def build_render_graph(graph: nx.Graph, view: str, focus: str) -> nx.Graph:
    if view == "full":
        return graph

    page_graph = nx.DiGraph()
    allowed_nodes: set[str] = set()

    for node_id, attrs in graph.nodes(data=True):
        if include_page(attrs, focus):
            allowed_nodes.add(node_id)
            page_graph.add_node(node_id, **attrs)

    for source, target, attrs in graph.edges(data=True):
        relation = str(attrs.get("relation", ""))
        if relation != "internal_link":
            continue
        if source not in allowed_nodes or target not in allowed_nodes:
            continue
        page_graph.add_edge(source, target, **attrs)

    return page_graph


def main() -> None:
    args = parse_args()
    repo_root = args.repo_root.resolve() if args.repo_root else find_repo_root(Path(__file__).resolve())
    build.configure_workspace(repo_root, args.config)
    report_date = args.report_date or date.today().isoformat()

    input_gexf = args.input_gexf
    if input_gexf is None:
        input_gexf = repo_root / "research" / f"seo-graph-{report_date}.gexf"
    elif not input_gexf.is_absolute():
        input_gexf = (repo_root / input_gexf).resolve()

    output_html = args.output_html
    if output_html is None:
        output_html = repo_root / "research" / f"seo-graph-{report_date}.html"
    elif not output_html.is_absolute():
        output_html = (repo_root / output_html).resolve()

    if not input_gexf.exists():
        raise FileNotFoundError(f"Input GEXF not found: {input_gexf}")

    try:
        from pyvis.network import Network
    except ImportError:
        raise SystemExit(
            "Missing dependency 'pyvis'. Install skill deps with: "
            f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
        )

    raw_graph = nx.read_gexf(input_gexf)
    graph = build_render_graph(raw_graph, view=args.view, focus=args.focus)

    network = Network(
        height=args.height,
        width=args.width,
        directed=True,
        bgcolor="#FAF9F7",
        font_color="#2D2A26",
        cdn_resources="remote",
    )
    if args.physics:
        network.barnes_hut(
            gravity=-20000,
            central_gravity=0.2,
            spring_length=180,
            spring_strength=0.03,
            damping=0.2,
        )

    for node_id, attrs in graph.nodes(data=True):
        title = attrs.get("title") or attrs.get("label") or str(node_id)
        label = shorten_label(title) if attrs.get("node_type") == "page" else shorten_label(title, 32)
        degree = int(graph.degree(node_id))
        color, shape, size = node_style(attrs, degree)

        network.add_node(
            node_id,
            label=label,
            title=tooltip(attrs),
            color=color,
            shape=shape,
            size=size,
            group=attrs.get("page_type") or attrs.get("node_type") or "other",
        )

    for source, target, attrs in graph.edges(data=True):
        relation = str(attrs.get("relation", ""))
        weight = float(attrs.get("weight", 1.0))
        network.add_edge(
            source,
            target,
            title=relation or "edge",
            value=max(1.0, weight),
            color=edge_color(relation),
            arrows="to",
            width=min(4.0, 0.8 + weight * 0.8),
        )

    physics_enabled = "true" if args.physics else "false"
    edge_smooth = "dynamic" if args.physics else "discrete"
    network.set_options(
        f"""
        {{
          "interaction": {{"hover": true, "multiselect": true, "navigationButtons": true}},
          "nodes": {{"font": {{"size": 13, "face": "Arial"}}, "borderWidth": 1}},
          "edges": {{"smooth": {{"enabled": true, "type": "{edge_smooth}"}}}},
          "layout": {{"improvedLayout": true, "randomSeed": 42}},
          "physics": {{"enabled": {physics_enabled}, "solver": "barnesHut"}}
        }}
        """
    )

    output_html.parent.mkdir(parents=True, exist_ok=True)
    network.write_html(str(output_html), open_browser=False)
    print(f"view: {args.view}")
    print(f"focus: {args.focus}")
    print(f"nodes: {graph.number_of_nodes()} edges: {graph.number_of_edges()}")
    print(f"html: {output_html}")


if __name__ == "__main__":
    main()
