# How the docs are checked against the code

I wrote a custom checker, `tools/docs_check.py`, using `pytest` and `pytest-asyncio`. It didn't use a docs framework such as `doctest` or a Markdown-testing plugin. For every Markdown page it works like this:

1. It extracts the Python code blocks. A fence with `title="shop/infrastructure/orm.py"` is written to that path, and blocks with the same title are appended in page order.
2. It assembles them into a real project (`shop/`, `tests/`, `scripts/`) and runs `pytest` on it. For the tutorial it does this at every chapter boundary, so chapter 5 is tested with chapters 1–4 already in place. Pages with dataclass/attrs tabs are run once per flavor.
3. It runs the `scripts/*.py` blocks and compares their printed output with the text block shown on the page.
4. For how-to pages that change existing code, it applies the diff shown on the page with `patch` to the finished tutorial project, then runs the tests.
5. It type-checks the assembled code with `pyrefly` and checks every internal link and heading anchor.
6. Separately, I loaded each documented module with `griffe` (to confirm every `mkdocstrings` target exists) and rendered the pages with Python-Markdown (to catch broken tables or fences).

The checker finds pages by the `<!-- docs-test: ... -->` comments I left in them. The code the docs call runs against your real modules, so a stale name or signature fails the run. The one thing it can't check is whether the prose says the right thing.


**Use plain fenced `python` blocks for most examples, and add invisible comments or fence titles only when you need the checker to handle them differently.** Each use case below shows the syntax and a minimal example.

### Runnable example

Any untitled `python` block is run. On non-tutorial pages it goes into `snippets.py`, so names defined earlier on the page are available to later blocks.

````markdown
```python
from fast_ddd.domain.aggregate import Aggregate

print(Aggregate.__name__)
```
````

### Tests

Write a function named `test_...` and the checker puts it in a test file, so it runs under pytest. A page with any test function keeps all its untitled code in one `test_snippets.py`.

````markdown
```python
def test_addition():
    assert 1 + 1 == 2
```
````

### Expected exception

Put `# raises ExceptionName` as the first line, and the checker wraps the block in `pytest.raises`.

````markdown
```python
# raises ValueError
int("not a number")
```
````

### Syntax check only

Put `<!-- docs-test: skip -->` on the line directly above the fence. The checker verifies the code parses but doesn't run it, which suits pseudocode or code that needs external services.

````markdown
<!-- docs-test: skip -->
```python
result = await repository.get(order_id)  # needs a live database
```
````

### Extend a module

Give the fence a `title` with a file path. Every block with the same title is appended in page order, so one page can add to a module from another page.

````markdown
```python title="shop/domain/order.py"
class Order:
    def __init__(self, order_id: str) -> None:
        self.order_id = order_id
```
````

### Script with expected output

A fence titled `scripts/...` is executed as a program. Follow it with a `text` block to check its printed output exactly.

````markdown
```python title="scripts/hello.py"
print("hello from docs")
```

```text
hello from docs
```
````

### Import the finished tutorial project

On a non-tutorial page, add `<!-- docs-test: uses tutorial -->` anywhere on the page. The checker copies the complete tutorial project in first, so the page's code can import from it.

````markdown
<!-- docs-test: uses tutorial -->
```python
from shop.domain.order import Order

order = Order("A-1")
```
````

### Dataclass or attrs variants

Put the fence inside an `=== "dataclass"` or `=== "attrs"` tab, indented under the tab label. The checker runs it only in the matching flavor.

````markdown
=== "dataclass"

    ```python
    from dataclasses import dataclass

    @dataclass
    class Point:
        x: int
    ```

=== "attrs"

    ```python
    from attrs import define

    @define
    class Point:
        x: int
    ```
````

### Macros

Write `{{ import_name }}` or `{{ project_name }}` inside the code, and the checker substitutes the real values before running it.

````markdown
```python
from {{ import_name }}.domain.aggregate import Aggregate
```
````

### Patch the project

Use a `diff` block with `a/` and `b/` paths. The checker applies it with `patch -p1` before running the page's tests.

````markdown
```diff
--- a/shop/domain/order.py
+++ b/shop/domain/order.py
@@ -1,2 +1,3 @@
 class Order:
+    status: str = "new"
```
````

Keep new examples on non-tutorial pages unless you need the tutorial's chapter ordering, since tutorial blocks are assembled cumulatively and can break if you add out-of-order code.
