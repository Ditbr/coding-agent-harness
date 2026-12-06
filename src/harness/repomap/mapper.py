"""Lightweight Python AST RepoMapper (V0.1 baseline before Week 4 Tree-sitter + PageRank)."""

from __future__ import annotations

import ast
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from harness.runtime.base import SandboxRuntime

if TYPE_CHECKING:
    import networkx as nx
    from tree_sitter import Node, Parser


@dataclass(slots=True)
class _PythonFileIndex:
    path: str
    fingerprint: bytes
    symbols: list[tuple[str, str]]
    references: Counter[str]


@dataclass(slots=True)
class _RankedIndex:
    files: list[_PythonFileIndex]
    definitions: dict[str, list[tuple[str, str]]]
    graph: nx.DiGraph
    minimum_block: int


class RepoMapper:
    """Extracts a compact class/function signature skeleton under a rough token budget."""

    def __init__(self, runtime: SandboxRuntime) -> None:
        self.runtime = runtime
        self._ranked_index: _RankedIndex | None = None

    def build_map(self, focus_files: list[str] | None = None, max_tokens: int = 1500) -> str:
        focus = set(focus_files or [])
        py_files = [f for f in self.runtime.list_files(".") if f.endswith(".py")]
        # Prioritize focus files first, then shorter/shallower module paths
        py_files.sort(key=lambda f: (0 if f in focus else 1, f.count("/"), f))

        max_chars = max_tokens * 4
        sections: list[str] = []
        used_chars = 0

        for rel_path in py_files:
            skeleton = self._extract_python_skeleton(rel_path)
            if not skeleton:
                continue
            block = f"{rel_path}:\n{skeleton}\n"
            if used_chars + len(block) > max_chars:
                break
            sections.append(block)
            used_chars += len(block)

        if not sections:
            return "(No Python symbols indexed in repository.)"
        return "\n".join(sections).strip()

    def build_ranked_map(
        self, query: str = "", focus_files: list[str] | None = None, max_tokens: int = 1500,
    ) -> str:
        try:
            import networkx as nx
            import tree_sitter_python
            from tree_sitter import Language, Parser
        except ImportError as exc:
            raise RuntimeError("Install the repomap extra to use the ranked repository map") from exc

        index = self._get_ranked_index(Parser(Language(tree_sitter_python.language())), nx.DiGraph())
        definitions = index.definitions
        if not definitions:
            return "(No Python symbols indexed in repository.)"

        words = {word.lower() for word in re.findall(r"[A-Za-z_]\w+", query)}
        focus = set(focus_files or [])
        prior = {}
        for path, symbols in definitions.items():
            identifiers = {item.lower() for item in re.findall(r"[A-Za-z_]\w+", path)}
            identifiers.update(name.lower() for name, _ in symbols)
            prior[path] = 1 + 12 * len(words & identifiers) + 30 * (path in focus)
        scores = nx.pagerank(index.graph, personalization=prior, weight="weight", max_iter=200)
        ranked = sorted(definitions, key=lambda path: (path not in focus, -scores[path], path))

        remaining = max_tokens * 4
        blocks: list[str] = []
        for path in ranked:
            if remaining < index.minimum_block:
                break
            header = f"{path}:"
            section_cap = min(remaining, max(240, max_tokens * 4 // 4))
            budget = section_cap - len(header) - 1
            if budget <= 0:
                continue
            block = [header]
            prioritized = sorted(definitions[path], key=lambda symbol: symbol[0].lower() not in words)
            for _, signature in prioritized:
                if len(signature) + 1 <= budget:
                    block.append(signature)
                    budget -= len(signature) + 1
            if len(block) > 1:
                blocks.append("\n".join(block))
                remaining -= section_cap - budget
        return "\n".join(blocks) or "(No Python symbols fit the repository map budget.)"

    def _get_ranked_index(self, parser: Parser, graph: nx.DiGraph) -> _RankedIndex:
        cached = self._ranked_index
        previous = iter(cached.files if cached is not None else ())
        snapshot = []
        changed = False
        for path, source in self.runtime.python_sources():
            encoded = source.encode("utf-8")
            fingerprint = hashlib.sha256(encoded).digest()
            old = next(previous, None)
            # Hash what the parser would see, even if size and mtime match.
            if old is not None and old.path == path and old.fingerprint == fingerprint:
                snapshot.append(old)
                continue
            symbols, references = self._index_python(parser.parse(encoded).root_node)
            snapshot.append(_PythonFileIndex(path, fingerprint, symbols, references))
            changed = True
        if cached is not None and not changed and next(previous, None) is None:
            return cached

        definitions = {}
        references_by_path = {}
        owners: dict[str, set[str]] = defaultdict(set)
        for file in snapshot:
            graph.add_node(file.path)
            definitions[file.path] = file.symbols
            references_by_path[file.path] = file.references
            for name, _ in file.symbols:
                owners[name].add(file.path)

        for source, names in references_by_path.items():
            weights: dict[str, float] = {}
            for name, count in names.items():
                targets = owners.get(name)
                if targets is None:
                    continue
                target_count = len(targets) - (source in targets)
                if 0 < target_count <= 8:
                    weight = min(count, 4) / target_count
                    for target in targets:
                        if target != source:
                            weights[target] = weights.get(target, 0) + weight
            for target, weight in weights.items():
                graph.add_edge(source, target, weight=weight)

        minimum_block = min(
            (len(path) + len(signature) + 3
             for path, symbols in definitions.items() for _, signature in symbols),
            default=0,
        )
        index = _RankedIndex(snapshot, definitions, graph, minimum_block)
        self._ranked_index = index
        return index

    @staticmethod
    def _index_python(root: Node) -> tuple[list[tuple[str, str]], Counter[str]]:
        symbols = []
        references: Counter[str] = Counter()
        stack: list[tuple[Node, tuple[str, ...]]] = [(root, ())]
        while stack:
            node, scopes = stack.pop()
            node_type = node.type
            name_node = None
            if node_type in {"class_definition", "function_definition"}:
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = cast(bytes, name_node.text).decode("utf-8")
                    if len(scopes) < 2:
                        params = node.child_by_field_name("parameters")
                        args = " ".join(cast(bytes, params.text).decode("utf-8").split()) if params else ""
                        kind = "class" if node_type == "class_definition" else "def"
                        symbols.append((name, f"{node.start_point.row + 1}: {kind} {'.'.join((*scopes, name))}{args}"))
                    scopes = (*scopes, name)
            if node_type == "identifier":
                references[cast(bytes, node.text).decode("utf-8")] += 1
                continue
            child_count = node.named_child_count
            if child_count > 16:
                # Indexed lookups can scan many siblings on very wide nodes.
                stack.extend((child, scopes) for child in reversed(node.named_children)
                             if child != name_node)
            else:
                for child_index in range(child_count - 1, -1, -1):
                    child = node.named_child(child_index)
                    if child is not None and child != name_node:
                        stack.append((child, scopes))
        return symbols, references

    def _extract_python_skeleton(self, rel_path: str) -> str:
        try:
            source = self.runtime.read_file(rel_path)
            tree = ast.parse(source, filename=rel_path)
        except (OSError, UnicodeDecodeError, SyntaxError):
            return ""

        lines: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                lines.append(f"│ class {node.name}:")
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = ast.unparse(item.args) if hasattr(ast, "unparse") else "..."
                        prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
                        lines.append(f"│     {prefix} {item.name}({args})")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = ast.unparse(node.args) if hasattr(ast, "unparse") else "..."
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                lines.append(f"│ {prefix} {node.name}({args})")
        return "\n".join(lines)
