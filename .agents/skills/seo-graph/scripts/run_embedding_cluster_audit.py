#!/usr/bin/env python3
"""Dense-embedding article overlap, H2 section cannibalization, and competitor cluster whitespace audit.

Zero required third-party dependencies (accelerates automatically with NumPy when installed).
Portable across any Markdown/MDX content repository with no project-specific hardcoding.
Supports OpenAI embeddings (`text-embedding-3-small`), local `sentence-transformers`,
or deterministic hashed vectors for offline tests, with a persistent content-addressed disk cache.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
H2_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
HEADING_RE = re.compile(r"^#{2,3}\s+(.+?)\s*$", re.MULTILINE)
MDX_TAG_RE = re.compile(r"<[A-Za-z][^>]*?/?>|</[A-Za-z][^>]*?>")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
TOKEN_RE = re.compile(r"[a-z0-9\u00c0-\u024f']+")


@dataclass(frozen=True)
class ArticleDoc:
    slug: str
    path: str
    collection: str
    title: str
    description: str
    headings: tuple[str, ...]
    embed_text: str
    word_count: int


@dataclass(frozen=True)
class SectionDoc:
    article_slug: str
    article_title: str
    collection: str
    heading: str
    embed_text: str
    word_count: int


@dataclass(frozen=True)
class KeywordRow:
    keyword: str
    volume: int
    kd: float
    cpc: float
    competitors: tuple[str, ...]


def _normalize_vec(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return vec
    return [x / norm for x in vec]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _add_vecs(a: Sequence[float], b: Sequence[float]) -> list[float]:
    return [x + y for x, y in zip(a, b)]


def _pairwise_cosine(vecs: list[list[float]]) -> list[list[float]]:
    if not vecs:
        return []
    if np is not None:
        arr = np.asarray(vecs, dtype=np.float32)
        return (arr @ arr.T).tolist()
    n = len(vecs)
    out = [[0.0] * n for _ in range(n)]
    for i in range(n):
        vi = vecs[i]
        out[i][i] = 1.0
        for j in range(i + 1, n):
            s = _dot(vi, vecs[j])
            out[i][j] = s
            out[j][i] = s
    return out


def parse_content_dir_spec(spec: str) -> tuple[str, Path]:
    """Parse `label=path` or plain `path` into `(collection_label, Path)`."""
    if "=" in spec and not Path(spec).exists():
        label, raw_path = spec.split("=", 1)
        path = Path(raw_path).expanduser()
        return label.strip() or path.name, path
    path = Path(spec).expanduser()
    return path.name, path


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    match = FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw
    fm: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line or line.lstrip().startswith("-"):
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and val:
            fm[key] = val
    return fm, raw[match.end() :]


def clean_markdown(body: str) -> str:
    text = CODE_FENCE_RE.sub(" ", body)
    text = MD_LINK_RE.sub(r"\1", text)
    text = MDX_TAG_RE.sub(" ", text)
    text = re.sub(r"[*_`>|#]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def load_articles_and_sections(
    content_specs: Sequence[tuple[str, Path]],
    *,
    max_body_words: int = 900,
    min_section_words: int = 50,
) -> tuple[list[ArticleDoc], list[SectionDoc]]:
    articles: list[ArticleDoc] = []
    sections: list[SectionDoc] = []

    for collection, root in content_specs:
        if not root.exists():
            continue
        files = sorted(
            p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in {".md", ".mdx"}
        )
        for path in files:
            raw = path.read_text(encoding="utf-8", errors="replace")
            fm, body = parse_frontmatter(raw)
            slug = fm.get("slug") or path.stem
            title = fm.get("title") or slug.replace("-", " ").title()
            description = fm.get("description") or ""
            headings = tuple(h.strip() for h in HEADING_RE.findall(body) if h.strip())
            cleaned = clean_markdown(body)
            words = cleaned.split()
            excerpt = " ".join(words[:max_body_words])
            embed_parts = [f"Title: {title}"]
            if description:
                embed_parts.append(f"Summary: {description}")
            if headings:
                embed_parts.append("Headings: " + " | ".join(headings[:16]))
            embed_parts.append(excerpt)
            articles.append(
                ArticleDoc(
                    slug=slug,
                    path=str(path),
                    collection=collection,
                    title=title,
                    description=description,
                    headings=headings,
                    embed_text="\n".join(embed_parts),
                    word_count=len(words),
                )
            )

            matches = list(H2_RE.finditer(body))
            for idx, m in enumerate(matches):
                heading = m.group(1).strip()
                start = m.end()
                end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
                sec_clean = clean_markdown(body[start:end])
                sec_words = sec_clean.split()
                if len(sec_words) < min_section_words:
                    continue
                sec_excerpt = " ".join(sec_words[:260])
                sections.append(
                    SectionDoc(
                        article_slug=slug,
                        article_title=title,
                        collection=collection,
                        heading=heading,
                        embed_text=f"Article: {title}\nSection: {heading}\n{sec_excerpt}",
                        word_count=len(sec_words),
                    )
                )

    return articles, sections


def load_competitor_keywords(
    paths: Sequence[Path],
    *,
    exclude_terms: Sequence[str] = (),
    include_regex: str | None = None,
    min_volume: int = 30,
) -> list[KeywordRow]:
    agg: dict[str, dict[str, Any]] = {}
    excl = [t.lower().strip() for t in exclude_terms if t.strip()]
    inc_re = re.compile(include_regex, re.IGNORECASE) if include_regex else None

    def ingest(kw: str, vol: Any, kd: Any, cpc: Any, comp: str) -> None:
        clean_kw = re.sub(r"\s+", " ", (kw or "").strip().lower())
        if not clean_kw:
            return
        if excl and any(t in clean_kw for t in excl):
            return
        if inc_re and not inc_re.search(clean_kw):
            return
        v = int(vol or 0)
        if v < min_volume:
            return
        k_val = float(kd) if isinstance(kd, (int, float)) else 20.0
        c_val = float(cpc) if isinstance(cpc, (int, float)) else 0.0
        row = agg.setdefault(
            clean_kw, {"volume": v, "kd": k_val, "cpc": c_val, "competitors": set()}
        )
        row["volume"] = max(row["volume"], v)
        row["cpc"] = max(row["cpc"], c_val)
        row["kd"] = min(row["kd"], k_val)
        if comp:
            row["competitors"].add(comp)

    for path in paths:
        if not path.exists():
            continue
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8", newline="") as f:
                for rec in csv.DictReader(f):
                    ingest(
                        rec.get("keyword", ""),
                        rec.get("volume") or rec.get("search_volume") or 0,
                        rec.get("kd") or rec.get("keyword_difficulty") or 20,
                        rec.get("cpc") or 0,
                        rec.get("competitor") or rec.get("domain") or "",
                    )
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for it in data:
                    ingest(
                        it.get("keyword", ""),
                        it.get("volume") or it.get("search_volume"),
                        it.get("kd") or it.get("keyword_difficulty"),
                        it.get("cpc"),
                        it.get("competitor") or it.get("domain") or "",
                    )
            elif isinstance(data, dict):
                if "competitor_commercial" in data:
                    for dom, items in (data["competitor_commercial"] or {}).items():
                        for it in items or []:
                            rk = it.get("rank")
                            if rk is not None and rk > 15:
                                continue
                            ingest(
                                it.get("keyword", ""),
                                it.get("volume"),
                                it.get("kd"),
                                it.get("cpc"),
                                f"{dom}#{rk}" if rk else dom,
                            )
                if "seed_ideas" in data:
                    for seed, items in (data["seed_ideas"] or {}).items():
                        for it in items or []:
                            ingest(
                                it.get("keyword", ""),
                                it.get("volume"),
                                it.get("kd"),
                                it.get("cpc"),
                                f"seed:{seed}",
                            )
                if "domains" in data:
                    for dom, info in (data["domains"] or {}).items():
                        for it in (info or {}).get("items") or []:
                            rk = it.get("rank")
                            if rk is not None and rk > 10:
                                continue
                            ingest(
                                it.get("keyword", ""),
                                it.get("volume"),
                                it.get("kd"),
                                it.get("cpc"),
                                f"{dom}#{rk}" if rk else dom,
                            )

    rows = [
        KeywordRow(
            keyword=kw,
            volume=v["volume"],
            kd=v["kd"],
            cpc=v["cpc"],
            competitors=tuple(sorted(v["competitors"])),
        )
        for kw, v in agg.items()
    ]
    rows.sort(key=lambda r: r.volume, reverse=True)
    return rows


class DenseEmbedder:
    """Pluggable embedder with persistent gzipped JSON disk cache keyed by (model, sha256)."""

    def __init__(self, provider: str, model: str, cache_dir: Path, api_key: str | None = None):
        self.provider = provider
        self.model = model
        self.cache_dir = cache_dir
        self.api_key = api_key
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        safe_model = re.sub(r"[^a-zA-Z0-9_-]", "_", model)
        self.cache_file = self.cache_dir / f"vectors_{provider}_{safe_model}.json.gz"
        self._cache: dict[str, list[float]] = {}
        self._dirty = False
        self._st_model = None
        if self.cache_file.exists():
            try:
                with gzip.open(self.cache_file, "rt", encoding="utf-8") as f:
                    self._cache = json.load(f)
            except Exception:
                self._cache = {}

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model}\n{text}".encode("utf-8")).hexdigest()[:32]

    def _embed_openai_batch(self, texts: list[str]) -> list[list[float]]:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY required for openai embed provider")
        payload = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/embeddings",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        items = sorted(body["data"], key=lambda x: x["index"])
        return [_normalize_vec([float(x) for x in item["embedding"]]) for item in items]

    def _embed_hash(self, texts: list[str], dim: int = 512) -> list[list[float]]:
        vecs: list[list[float]] = []
        for text in texts:
            v = [0.0] * dim
            for tok in TOKEN_RE.findall(text.lower()):
                idx = int.from_bytes(hashlib.sha256(tok.encode()).digest()[:8], "big") % dim
                v[idx] += 1.0
            vecs.append(_normalize_vec(v))
        return vecs

    def _embed_st(self, texts: list[str]) -> list[list[float]]:
        if self._st_model is None:
            from sentence_transformers import SentenceTransformer  # type: ignore

            self._st_model = SentenceTransformer(self.model)
        arr = self._st_model.encode(texts, normalize_embeddings=True)
        return [[float(x) for x in row] for row in arr]

    def embed(self, texts: Sequence[str], batch_size: int = 96) -> list[list[float]]:
        keys = [self._key(t) for t in texts]
        missing_idx = [i for i, k in enumerate(keys) if k not in self._cache]
        if missing_idx:
            for start in range(0, len(missing_idx), batch_size):
                chunk_idx = missing_idx[start : start + batch_size]
                chunk_texts = [texts[i] for i in chunk_idx]
                if self.provider == "openai":
                    vecs = self._embed_openai_batch(chunk_texts)
                elif self.provider == "sentence-transformers":
                    vecs = self._embed_st(chunk_texts)
                else:
                    vecs = self._embed_hash(chunk_texts)
                for idx, vec in zip(chunk_idx, vecs):
                    self._cache[keys[idx]] = vec
                self._dirty = True
            self.save_cache()
        return [self._cache[k] for k in keys]

    def save_cache(self) -> None:
        if self._dirty and self._cache:
            with gzip.open(self.cache_file, "wt", encoding="utf-8") as f:
                json.dump(self._cache, f)
            self._dirty = False


def greedy_cosine_clusters(
    rows: Sequence[KeywordRow], vectors: list[list[float]], threshold: float
) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    centroids: list[list[float]] = []

    for idx, row in enumerate(rows):
        vec = vectors[idx]
        best_c = -1
        best_sim = -1.0
        for c_idx, cent in enumerate(centroids):
            sim = _dot(vec, cent)
            if sim > best_sim:
                best_sim = sim
                best_c = c_idx
        if best_c >= 0 and best_sim >= threshold:
            cl = clusters[best_c]
            cl["members"].append(row)
            sum_vec = _add_vecs(cl["_sum"], vec)
            cl["_sum"] = sum_vec
            centroids[best_c] = _normalize_vec(sum_vec)
        else:
            clusters.append({"lead": row, "members": [row], "_sum": list(vec)})
            centroids.append(list(vec))

    out: list[dict[str, Any]] = []
    for cl, cent in zip(clusters, centroids):
        members: list[KeywordRow] = cl["members"]
        total_vol = sum(m.volume for m in members)
        avg_cpc = sum(m.cpc for m in members) / len(members)
        avg_kd = sum(m.kd for m in members) / len(members)
        comps = sorted({c for m in members for c in m.competitors})
        priority = round(total_vol * max(avg_cpc, 0.5) / (avg_kd + 10.0), 1)
        out.append(
            {
                "lead_keyword": cl["lead"].keyword,
                "size": len(members),
                "total_volume": total_vol,
                "max_volume": max(m.volume for m in members),
                "avg_cpc": round(avg_cpc, 2),
                "avg_kd": round(avg_kd, 1),
                "priority_score": priority,
                "competitors": comps[:6],
                "keywords": [m.keyword for m in members[:10]],
                "_centroid": cent,
            }
        )
    return out


def load_openai_key(env_file: Path | None) -> str | None:
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"].strip()
    if env_file and env_file.exists():
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if line.startswith("OPENAI_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def run_audit(
    *,
    content_specs: Sequence[tuple[str, Path]],
    competitor_paths: Sequence[Path] = (),
    exclude_terms: Sequence[str] = (),
    include_regex: str | None = None,
    min_volume: int = 50,
    provider: str = "hash",
    model: str | None = None,
    api_key: str | None = None,
    cache_dir: Path = Path(".cache/seo-embeddings"),
    ignore_same_collections: Sequence[str] = (),
    article_overlap_threshold: float = 0.78,
    section_overlap_threshold: float = 0.84,
    cluster_threshold: float = 0.74,
    covered_threshold: float = 0.70,
    adjacent_threshold: float = 0.55,
    skip_sections: bool = False,
) -> dict[str, Any]:
    resolved_model = model or (
        "text-embedding-3-small" if provider == "openai" else "all-MiniLM-L6-v2"
    )
    ignored = {c.strip() for c in ignore_same_collections if c.strip()}
    articles, sections = load_articles_and_sections(content_specs)
    if skip_sections:
        sections = []
    if not articles:
        raise ValueError("No Markdown/MDX articles found in supplied --content-dir paths.")

    embedder = DenseEmbedder(
        provider=provider, model=resolved_model, cache_dir=cache_dir, api_key=api_key
    )
    art_vecs = embedder.embed([a.embed_text for a in articles])
    sec_vecs = embedder.embed([s.embed_text for s in sections]) if sections else []

    sim_mat = _pairwise_cosine(art_vecs)
    article_overlaps: list[dict[str, Any]] = []
    for i in range(len(articles)):
        for j in range(i + 1, len(articles)):
            if (
                articles[i].collection == articles[j].collection
                and articles[i].collection in ignored
            ):
                continue
            score = sim_mat[i][j]
            if score >= article_overlap_threshold:
                article_overlaps.append(
                    {
                        "similarity": round(score, 4),
                        "a_slug": articles[i].slug,
                        "a_collection": articles[i].collection,
                        "a_title": articles[i].title,
                        "b_slug": articles[j].slug,
                        "b_collection": articles[j].collection,
                        "b_title": articles[j].title,
                    }
                )
    article_overlaps.sort(key=lambda x: x["similarity"], reverse=True)

    section_overlaps: list[dict[str, Any]] = []
    if len(sections) > 1:
        sec_mat = _pairwise_cosine(sec_vecs)
        for i in range(len(sections)):
            for j in range(i + 1, len(sections)):
                if sections[i].article_slug == sections[j].article_slug:
                    continue
                if (
                    sections[i].collection == sections[j].collection
                    and sections[i].collection in ignored
                ):
                    continue
                score = sec_mat[i][j]
                if score >= section_overlap_threshold:
                    section_overlaps.append(
                        {
                            "similarity": round(score, 4),
                            "a_slug": sections[i].article_slug,
                            "a_collection": sections[i].collection,
                            "a_heading": sections[i].heading,
                            "b_slug": sections[j].article_slug,
                            "b_collection": sections[j].collection,
                            "b_heading": sections[j].heading,
                        }
                    )
        section_overlaps.sort(key=lambda x: x["similarity"], reverse=True)

    whitespace: dict[str, list[dict[str, Any]]] = {"missing": [], "adjacent": [], "covered": []}
    kw_rows = load_competitor_keywords(
        competitor_paths,
        exclude_terms=exclude_terms,
        include_regex=include_regex,
        min_volume=min_volume,
    )
    if kw_rows:
        kw_vecs = embedder.embed([f"Search query: {r.keyword}" for r in kw_rows])
        clusters = greedy_cosine_clusters(kw_rows, kw_vecs, threshold=cluster_threshold)
        for cl in clusters:
            cent = cl.pop("_centroid")
            best_i = 0
            best_sim = -1.0
            for idx, av in enumerate(art_vecs):
                s = _dot(av, cent)
                if s > best_sim:
                    best_sim = s
                    best_i = idx
            cl["nearest_article_slug"] = articles[best_i].slug
            cl["nearest_article_title"] = articles[best_i].title
            cl["nearest_similarity"] = round(best_sim, 4)
            if best_sim >= covered_threshold:
                cl["status"] = "covered"
                whitespace["covered"].append(cl)
            elif best_sim >= adjacent_threshold:
                cl["status"] = "adjacent"
                whitespace["adjacent"].append(cl)
            else:
                cl["status"] = "missing"
                whitespace["missing"].append(cl)
        for bucket in whitespace.values():
            bucket.sort(key=lambda x: x["priority_score"], reverse=True)

    return {
        "provider": provider,
        "model": resolved_model,
        "article_count": len(articles),
        "section_count": len(sections),
        "competitor_keyword_count": len(kw_rows),
        "article_overlaps": article_overlaps[:50],
        "section_overlaps": section_overlaps[:50],
        "whitespace": {k: v[:30] for k, v in whitespace.items()},
    }


def render_markdown(report: dict[str, Any], *, article_threshold: float, section_threshold: float, adjacent_threshold: float, covered_threshold: float) -> str:
    md_lines = [
        "# Dense-Embedding Content Overlap & Whitespace Audit",
        f"- **Model:** `{report['provider']}:{report['model']}` | **Articles:** {report['article_count']} | **H2 Sections:** {report['section_count']} | **Competitor Keywords:** {report['competitor_keyword_count']}",
        "",
        f"## 1. Highest Article-Level Overlap (`sim >= {article_threshold}`)",
        "| Sim | Article A | Article B |",
        "|---:|---|---|",
    ]
    for row in report["article_overlaps"][:20]:
        md_lines.append(f"| {row['similarity']:.3f} | `{row['a_slug']}` | `{row['b_slug']}` |")

    md_lines += [
        "",
        f"## 2. Highest Cross-Article H2 Section Overlap (`sim >= {section_threshold}`)",
        "| Sim | Article A / H2 | Article B / H2 |",
        "|---:|---|---|",
    ]
    for row in report["section_overlaps"][:20]:
        md_lines.append(
            f"| {row['similarity']:.3f} | `{row['a_slug']}` — {row['a_heading']} | `{row['b_slug']}` — {row['b_heading']} |"
        )

    if report["competitor_keyword_count"]:
        md_lines += [
            "",
            f"## 3. True Missing Clusters (`nearest_sim < {adjacent_threshold}`)",
            "| Priority | Lead Keyword | Vol | Avg CPC | Avg KD | Nearest Existing Page | Sim | Competitors |",
            "|---:|---|---:|---:|---:|---|---:|---|",
        ]
        for cl in report["whitespace"]["missing"][:15]:
            md_lines.append(
                f"| {cl['priority_score']} | **{cl['lead_keyword']}** ({cl['size']}) | {cl['total_volume']} | ${cl['avg_cpc']:.2f} | {cl['avg_kd']} | `{cl['nearest_article_slug']}` | {cl['nearest_similarity']:.2f} | {', '.join(cl['competitors'][:3])} |"
            )

        md_lines += [
            "",
            f"## 4. Adjacent Clusters (`{adjacent_threshold} <= sim < {covered_threshold}`)",
            "| Priority | Lead Keyword | Vol | Avg CPC | Nearest Existing Page | Sim |",
            "|---:|---|---:|---:|---|---:|",
        ]
        for cl in report["whitespace"]["adjacent"][:15]:
            md_lines.append(
                f"| {cl['priority_score']} | **{cl['lead_keyword']}** ({cl['size']}) | {cl['total_volume']} | ${cl['avg_cpc']:.2f} | `{cl['nearest_article_slug']}` | {cl['nearest_similarity']:.2f} |"
            )

    return "\n".join(md_lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Dense-embedding article overlap, H2 section cannibalization, and competitor cluster whitespace audit."
    )
    parser.add_argument(
        "--content-dir",
        action="append",
        required=True,
        help="Content directory (`PATH` or `label=PATH`), repeatable.",
    )
    parser.add_argument(
        "--ignore-same-collection",
        action="append",
        default=[],
        help="Collection label to skip same-collection overlap pairs (e.g. `compare` templates).",
    )
    parser.add_argument("--competitor-keywords", action="append", default=[], type=Path)
    parser.add_argument("--exclude-terms", default="", help="Comma-separated terms to ignore in competitor keywords")
    parser.add_argument("--include-regex", default=None, help="Optional regex filter for competitor keywords")
    parser.add_argument("--min-volume", type=int, default=50)
    parser.add_argument("--embed-provider", choices=["auto", "openai", "sentence-transformers", "hash"], default="auto")
    parser.add_argument("--embed-model", default=None)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/seo-embeddings"))
    parser.add_argument("--article-overlap-threshold", type=float, default=0.78)
    parser.add_argument("--section-overlap-threshold", type=float, default=0.84)
    parser.add_argument("--cluster-threshold", type=float, default=0.74)
    parser.add_argument("--covered-threshold", type=float, default=0.70)
    parser.add_argument("--adjacent-threshold", type=float, default=0.55)
    parser.add_argument("--skip-sections", action="store_true")
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args()

    api_key = load_openai_key(args.env_file)
    provider = args.embed_provider
    if provider == "auto":
        provider = "openai" if api_key else "hash"

    content_specs = [parse_content_dir_spec(spec) for spec in args.content_dir]
    report = run_audit(
        content_specs=content_specs,
        competitor_paths=args.competitor_keywords,
        exclude_terms=args.exclude_terms.split(",") if args.exclude_terms else (),
        include_regex=args.include_regex,
        min_volume=args.min_volume,
        provider=provider,
        model=args.embed_model,
        api_key=api_key,
        cache_dir=args.cache_dir,
        ignore_same_collections=args.ignore_same_collection,
        article_overlap_threshold=args.article_overlap_threshold,
        section_overlap_threshold=args.section_overlap_threshold,
        cluster_threshold=args.cluster_threshold,
        covered_threshold=args.covered_threshold,
        adjacent_threshold=args.adjacent_threshold,
        skip_sections=args.skip_sections,
    )

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    md_text = render_markdown(
        report,
        article_threshold=args.article_overlap_threshold,
        section_threshold=args.section_overlap_threshold,
        adjacent_threshold=args.adjacent_threshold,
        covered_threshold=args.covered_threshold,
    )
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md_text, encoding="utf-8")
    print(md_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
