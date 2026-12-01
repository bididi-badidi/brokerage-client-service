import re
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
WORD = re.compile(r"[a-z0-9]+")


def load_docs(docs_dir: Path) -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(docs_dir.glob("*.md"))
    }


def split_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, list[str]]] = []
    heading = ""
    body: list[str] = []
    for line in text.splitlines():
        match = HEADING.match(line)
        if match:
            if heading or any(part.strip() for part in body):
                sections.append((heading, body))
            heading = match.group(2).strip()
            body = []
        else:
            body.append(line)
    if heading or any(part.strip() for part in body):
        sections.append((heading, body))
    return [(heading, "\n".join(body).strip()) for heading, body in sections]


def search_docs(docs: dict[str, str], query: str) -> list[dict]:
    tokens = WORD.findall(query.lower())
    if not tokens:
        raise ToolError(f"Empty search query '{query}'; provide keywords to search for.")
    results = []
    for filename, text in docs.items():
        for heading, body in split_sections(text):
            heading_lower = heading.lower()
            body_lower = body.lower()
            score = 0
            for token in tokens:
                pattern = rf"\b{re.escape(token)}\b"
                score += 3 * len(re.findall(pattern, heading_lower))
                score += len(re.findall(pattern, body_lower))
            if score > 0:
                results.append(
                    {
                        "filename": filename,
                        "section": heading,
                        "content": body,
                        "score": score,
                    }
                )
    results.sort(key=lambda item: (-item["score"], item["filename"], item["section"]))
    return results[:8]


def read_doc(docs: dict[str, str], filename: str) -> dict:
    name = filename.strip().removeprefix("data/docs/")
    if name not in docs:
        raise ToolError(
            f"Document '{filename}' not found; available documents: {', '.join(docs)}."
        )
    return {"filename": name, "content": docs[name]}


def list_docs(docs: dict[str, str]) -> list[dict]:
    entries = []
    for filename, text in docs.items():
        first_heading = next(
            (match.group(2) for line in text.splitlines() if (match := HEADING.match(line))),
            "",
        )
        entries.append({"filename": filename, "title": first_heading})
    return entries