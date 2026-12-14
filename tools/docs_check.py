"""Verify the documentation: every Python code block runs, every link resolves.

Conventions the checker understands (all invisible to readers):

* A fence with `title="path/to/file.py"` is written to that path. Blocks with the
  same title are APPENDED in page order, so a chapter can extend a module.
* An untitled python block belongs to the tutorial's domain module
  (`shop/domain/order.py`) on tutorial pages, or to `snippets.py` elsewhere.
* A block whose first line is `# raises SomeError` is run inside `pytest.raises`.
* `<!-- docs-test: skip -->` right before a fence: syntax-check only.
* `<!-- docs-test: uses tutorial -->` anywhere on a non-tutorial page: the
  finished tutorial project is copied in first, so the page can import from it.
* `{{ import_name }}` and `{{ project_name }}` are substituted like the macros do.
"""

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

DOCS = Path(sys.argv[1])
PY = sys.executable
PROJECT = Path(sys.argv[2] if len(sys.argv) > 3 else "./src")
TUTORIAL = [
    "modeling-the-domain",
    "entities-and-value-objects",
    "aggregates-and-invariants",
    "persistence-mapping",
    "repositories",
    "unit-of-work",
    "testing",
]
DOMAIN_MODULE = "shop/domain/order.py"
MACROS = {"{{ import_name }}": "fast_ddd", "{{ project_name }}": "fast-ddd"}

FENCE = re.compile(
    r"^(?P<indent>[ ]*)```(?P<info>[^\n]*)\n(?P<body>.*?)^(?P=indent)```[ ]*$",
    re.S | re.M,
)
COMMENT = re.compile(r"<!--(?P<text>.*?)-->", re.S)


@dataclass
class Block:
    page: Path
    line: int
    lang: str
    title: str | None
    code: str
    skip: bool
    tab: str | None = None
    expected: str | None = None


def macros(text: str) -> str:
    for key, value in MACROS.items():
        text = text.replace(key, value)
    return text


def parse(page: Path) -> tuple[list[Block], set[str]]:
    raw = macros(page.read_text())
    flags = {
        m.group("text").strip()
        for m in COMMENT.finditer(raw)
        if m.group("text").strip().startswith("docs-test:")
    }
    text = COMMENT.sub(
        lambda m: "@@SKIP@@" if m.group("text").strip() == "docs-test: skip" else "",
        raw,
    )
    blocks: list[Block] = []
    for m in FENCE.finditer(text):
        info = m.group("info").strip()
        lang = info.split()[0] if info else ""
        title = re.search(r'title="([^"]+)"', info)
        indent = len(m.group("indent"))
        code = textwrap.dedent(
            "\n".join(
                l[indent:] if l.startswith(" " * indent) else l
                for l in m.group("body").split("\n")
            )
        )
        before = text[: m.start()].rstrip().splitlines()[-1:] or [""]
        blocks.append(
            Block(
                page,
                text[: m.start()].count("\n") + 1,
                lang,
                title.group(1) if title else None,
                code,
                before[0].strip() == "@@SKIP@@",
                enclosing_tab(text[: m.start()], indent),
            )
        )
    for first, second in zip(blocks, blocks[1:]):
        if (
            first.title
            and first.title.startswith("scripts/")
            and second.lang == "text"
            and not second.title
        ):
            first.expected = second.code.strip()
    return blocks, flags


def enclosing_tab(before: str, indent: int) -> str | None:
    """Label of the `=== "label"` tab a fence sits in, if it is indented inside one."""
    if indent == 0:
        return None
    for line in reversed(before.splitlines()):
        if not line.strip() or line.startswith(" "):
            continue
        m = re.match(r'^===\s+"([^"]+)"', line)
        return m.group(1) if m else None
    return None


def wrap_raises(code: str) -> str:
    first = code.lstrip().splitlines()[0] if code.strip() else ""
    m = re.match(r"#\s*raises\s+([\w.]+)", first)
    if not m:
        return code
    return "import pytest as _pytest\nwith _pytest.raises({}):\n{}\n".format(
        m.group(1),
        textwrap.indent(code, "    "),
    )


def apply_diffs(blocks: list[Block], root: Path) -> list[str]:
    """Apply every `diff` block (unified diff with a/ b/ paths) to the project."""
    problems: list[str] = []
    for b in blocks:
        if b.lang != "diff" or b.skip:
            continue
        patch_file = root / ".page.patch"
        patch_file.write_text(b.code + "\n")
        result = subprocess.run(
            ["patch", "-p1", "-s", "-i", str(patch_file)],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            problems.append(
                f"{b.page.name}:{b.line}: the diff does not apply:\n{result.stdout}{result.stderr}"
            )
    return problems


def assemble(
    blocks: list[Block],
    root: Path,
    default_target: str,
    test_target: str = "tests/test_domain.py",
    flavor: str = "dataclass",
) -> list[str]:
    """Write the blocks to files under root. Returns syntax problems."""
    problems: list[str] = []
    for b in blocks:
        if b.lang != "python" or (b.tab in ("dataclass", "attrs") and b.tab != flavor):
            continue
        try:
            ast.parse(b.code)
        except SyntaxError as exc:
            problems.append(f"{b.page.name}:{b.line}: syntax error: {exc}")
            continue
        if b.skip:
            continue
        if b.title and b.title.endswith(" (complete)"):
            COMPLETE[b.title.removesuffix(" (complete)")] = b.code
            continue
        untitled_target = (
            test_target
            if re.search(r"^(async )?def test_", b.code, re.M)
            else default_target
        )
        target = root / (b.title or untitled_target)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a") as f:
            f.write(wrap_raises(b.code) + "\n\n")
    return problems


def scaffold(root: Path) -> None:
    for d in {p.parent for p in root.rglob("*.py")} | (
        {root / "shop"} if (root / "shop").exists() else set()
    ):
        cur = d
        while cur != root.parent and cur != root:
            (cur / "__init__.py").touch(exist_ok=True)
            cur = cur.parent
    (root / "pytest.ini").write_text(
        f"[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\npythonpath = . {PROJECT}\n"
    )


TYPECHECK = bool(os.environ.get("TYPECHECK"))


def typecheck(root: Path, label: str) -> list[str]:
    """Run pyrefly (default settings) over the assembled project."""
    targets = [
        str(p)
        for p in (
            root / "shop",
            root / "tests",
            root / "snippets.py",
            root / "test_snippets.py",
        )
        if p.exists()
    ]
    if not targets:
        return []
    result = subprocess.run(
        [
            "/home/claude/v313/bin/pyrefly",
            "check",
            *targets,
            "--python-interpreter-path",
            PY,
            "--search-path",
            str(root),
            "--search-path",
            PROJECT,
            "--output-format",
            "min-text",
        ],
        capture_output=True,
        text=True,
        cwd=root,
    )
    errors = [l for l in result.stdout.splitlines() if l.startswith("ERROR ")]
    if errors:
        print(f"  TYPE {label}: {len(errors)} pyrefly error(s)")
        return [f"{label}: pyrefly\n" + "\n".join(e[:230] for e in errors[:8])]
    print(f"  type {label:44} pyrefly: 0 errors")
    return []


SCRIPT_OUTPUTS: dict[str, str] = {}
COMPLETE: dict[str, str] = {}  # "complete listing" blocks: path -> code


def run_scripts(root: Path, blocks: list[Block], label: str) -> list[str]:
    problems: list[str] = []
    for b in blocks:
        if (
            not (b.title and b.title.startswith("scripts/"))
            or b.lang != "python"
            or b.skip
        ):
            continue
        result = subprocess.run(
            [PY, str(root / b.title)],
            capture_output=True,
            text=True,
            cwd=root,
            env={"PYTHONPATH": f"{root}:{PROJECT}", "PATH": "/usr/bin:/bin"},
        )
        if result.returncode != 0:
            problems.append(
                f"{label}: script {b.title} failed:\n"
                + (result.stdout + result.stderr)[-1500:]
            )
        elif b.expected is not None and result.stdout.strip() != b.expected:
            problems.append(
                f"{label}: script {b.title} printed\n---\n{result.stdout.strip()}\n--- but the page shows\n---\n{b.expected}\n---"
            )
        else:
            print(
                f"  ok   {label}: ran {b.title}"
                + (" (output matches the page)" if b.expected is not None else "")
            )
    return problems


def pytest(root: Path, label: str) -> list[str]:
    result = subprocess.run(
        [
            PY,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-x",
            "-W",
            "ignore::DeprecationWarning",
            str(root),
        ],
        capture_output=True,
        text=True,
        cwd=root,
    )
    if result.returncode == 0:
        tail = result.stdout.strip().splitlines()[-1]
        print(f"  ok   {label:44} {tail}")
        return []
    out = (result.stdout + result.stderr).strip().splitlines()
    print(f"  FAIL {label}")
    return [f"{label}:\n" + "\n".join(out[-40:])]


def run_snippets(root: Path, label: str) -> list[str]:
    """Run snippets.py (imported by a tiny test so the same environment is used)."""
    (root / "test_snippets_run.py").write_text(
        "def test_snippets_import():\n    import snippets  # noqa: F401\n"
    )
    return pytest(root, label)


def check_tutorial() -> list[str]:
    problems: list[str] = []
    chapters = [
        DOCS / "learn/tutorial" / f"{name}.md"
        for name in TUTORIAL
        if (DOCS / "learn/tutorial" / f"{name}.md").exists()
    ]
    for flavor in ("dataclass", "attrs"):
        print(
            f"Tutorial ({flavor} flavor), cumulative, one project per chapter boundary:"
        )
        for upto in range(1, len(chapters) + 1):
            root = Path(tempfile.mkdtemp(prefix="tutorial_"))
            for page in chapters[:upto]:
                blocks, _ = parse(page)
                problems += (
                    assemble(blocks, root, DOMAIN_MODULE, flavor=flavor)
                    if upto == len(chapters)
                    else assemble(blocks, root, DOMAIN_MODULE, flavor=flavor) and []
                )
            scaffold(root)
            label = f"{flavor}: chapters 1..{upto} (through {chapters[upto - 1].stem})"
            problems += pytest(root, label)
            problems += run_scripts(root, parse(chapters[upto - 1])[0], label)
            if upto == len(chapters) and flavor == "dataclass":
                shutil.rmtree("/tmp/tutorial_final", ignore_errors=True)
                shutil.copytree(root, "/tmp/tutorial_final")
                if COMPLETE:
                    alt = Path("/tmp/tutorial_complete")
                    shutil.rmtree(alt, ignore_errors=True)
                    shutil.copytree(root, alt)
                    for path, code in COMPLETE.items():
                        (alt / path).write_text(code)
                    problems += pytest(
                        alt,
                        "dataclass: the 'complete' listing replaces the incremental module",
                    )
                    if TYPECHECK:
                        problems += typecheck(alt, "tutorial (complete listing)")
            shutil.rmtree(root, ignore_errors=True)
    return problems


def check_other_page(
    page: Path,
    blocks: list[Block],
    flags: set[str],
    flavor: str,
    flavors: tuple[str, ...],
) -> list[str]:
    root = Path(tempfile.mkdtemp(prefix="page_"))
    base = (
        Path("/tmp/tutorial_complete")
        if Path("/tmp/tutorial_complete").exists()
        else Path("/tmp/tutorial_final")
    )

    if "docs-test: uses tutorial" in flags and base.exists():
        for item in base.iterdir():
            if item.name.startswith("test_") or item.name == ".page.patch":
                continue
            (shutil.copytree if item.is_dir() else shutil.copy)(item, root / item.name)

        tests = root / "tests"
        if tests.exists():
            for leftover in tests.glob("test_*.py"):
                leftover.unlink()

    has_tests = any(
        re.search(r"^(async )?def test_", b.code, re.M) and not b.title
        for b in blocks
        if b.lang == "python"
    )

    problems = assemble(
        blocks,
        root,
        "test_snippets.py" if has_tests else "snippets.py",
        "test_snippets.py",
        flavor=flavor,
    )

    scaffold(root)
    problems += apply_diffs(blocks, root)

    rel = f"{page.relative_to(DOCS)}"
    if len(flavors) > 1:
        rel += f" [{flavor}]"

    if any(b.lang == "python" and not b.skip for b in blocks):
        if (root / "snippets.py").exists():
            problems += run_snippets(root, rel)
        else:
            problems += pytest(root, rel)

        problems += run_scripts(root, blocks, rel)

        if TYPECHECK:
            problems += typecheck(root, rel)
    else:
        print(f"  ok   {rel:44} (syntax only)")

    shutil.rmtree(root, ignore_errors=True)
    return problems


def check_other_pages() -> list[str]:
    print("Other pages, each in its own project:")
    problems: list[str] = []
    tutorial_pages = {f"{n}.md" for n in TUTORIAL}

    for page in sorted(DOCS.rglob("*.md")):
        if page.name in tutorial_pages and "tutorial" in page.parts:
            continue

        blocks, flags = parse(page)
        if not any(b.lang == "python" for b in blocks):
            continue

        flavors = (
            ("dataclass", "attrs")
            if any(b.tab in ("dataclass", "attrs") for b in blocks)
            else ("dataclass",)
        )

        for flavor in flavors:
            problems += check_other_page(page, blocks, flags, flavor, flavors)

    return problems


def slug(heading: str) -> str:
    """Anchor id the way Python-Markdown's toc extension makes it."""
    text = re.sub(r"`([^`]*)`", r"\1", heading.strip())
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[\s-]+", "-", text)


def check_links() -> list[str]:
    print("Links and anchors:")
    problems: list[str] = []
    pages = {p.resolve(): p for p in DOCS.rglob("*.md")}
    anchors: dict[Path, set[str]] = {}
    for resolved, p in pages.items():
        text = COMMENT.sub("", macros(p.read_text()))
        text = FENCE.sub("", text)
        anchors[resolved] = {
            slug(h)
            for h in re.findall(r"^#{1,6}\s+(.+?)\s*(?:\{[^}]*\})?$", text, re.M)
        }
    count = 0
    for resolved, p in pages.items():
        text = FENCE.sub("", COMMENT.sub("", macros(p.read_text())))
        for m in re.finditer(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)", text):
            target = m.group(1)
            if re.match(r"^(https?:|mailto:)", target):
                continue
            path_part, _, anchor = urllib.parse.unquote(target).partition("#")
            count += 1
            dest = resolved if not path_part else (p.parent / path_part).resolve()
            if path_part and not dest.exists():
                problems.append(f"{p.relative_to(DOCS)}: broken link -> {target}")
            elif (
                anchor
                and dest in anchors
                and slug(anchor) not in anchors[dest]
                and anchor not in anchors[dest]
            ):
                problems.append(f"{p.relative_to(DOCS)}: missing anchor -> {target}")
    print(f"  checked {count} internal links in {len(pages)} pages")
    return problems


def main() -> int:
    mode = sys.argv[2] if len(sys.argv) > 2 else "all"
    problems: list[str] = []
    if mode in ("all", "tutorial"):
        problems += check_tutorial()
    if mode in ("all", "pages"):
        problems += check_other_pages()
    if mode in ("all", "links"):
        problems += check_links()
    print()
    if problems:
        print(f"{len(problems)} PROBLEM(S):")
        for item in problems:
            print("-", item)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
