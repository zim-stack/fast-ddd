# -------------------------------------------
# Docs
# -------------------------------------------

.PHONY: docs.install
docs.install: ## Example install docs dependency
	uv add --group docs <dependency>

.PHONY: docs.serve
docs.serve: ## Start docs server
	uv run mkdocs serve

# if using drawio diagrams
# ensure that alt text matches the page names inside the diagram,
# which are the tabs at the bottom of the draw.io editor,
# otherwise you get "Found 0 results for page name" warning and strict mode will fail the build
.PHONY: docs.build
docs.build: ## Generate static docs site
	uv run mkdocs build --strict

VERSION ?= 0.1.0
.PHONY: docs.release
docs.release: ## Publish a versioned docs release. Usage: make docs.release VERSION=0.1.0
	uv run mike deploy --push --update-aliases $(VERSION) latest
	uv run mike set-default --push latest

.PHONY: docs.deploy-dev
docs.deploy-dev: ## Publish the current master docs under the dev alias
	uv run mike deploy --push dev

.PHONY: docs.unpublish-all
docs.unpublish-all: ## Removes every published version from the gh-pages branch and push that change, so the live documentation site goes down.
	@read -p "This deletes ALL published docs. Type 'yes' to continue: " ans && [ "$$ans" = "yes" ] && uv run mike delete --all --push || echo "Aborted."

.PHONY: docs.unpublish-version
docs.unpublish-version: ## Removes one published docs version from gh-pages. Usage: make docs.unpublish-version VERSION=0.1.0
	@test -n "$(VERSION)" || (echo "VERSION is required. Usage: make docs.unpublish-version VERSION=0.1.0" && exit 1)
	@read -p "This deletes docs version $(VERSION). Type 'yes' to continue: " ans && [ "$$ans" = "yes" ] && uv run mike delete --push $(VERSION) || echo "Aborted."

.PHONY: docs.list-versions
docs.list-versions: ## List all published docs versions on gh-pages
	uv run mike list

.PHONY: docs.pygmentize
docs.pygmentize-css: ## Generate light and dark Pygments CSS for MkDocs Material (uses DARK and LIGHT style names from https://pygments-styles.org)
	uv run pygmentize -S $(DARK) -f html -a '[data-md-color-scheme="slate"] .highlight' > docs/_stylesheets/code-dark.css
	uv run pygmentize -S $(LIGHT) -f html -a '[data-md-color-scheme="default"] .highlight' > docs/_stylesheets/code-light.css

.PHONY: test-docs
docs.test: ## Verify that the code and links in your documentation actually work, so examples don't silently go stale
	uv run tools/docs_check.py docs

# -------------------------------------------
# Code quality
# -------------------------------------------

.PHONY: tach.sync
tach.sync:  ## Sync dependency rules with actual code
	uv run tach sync

.PHONY: tach.check
tach.check:  ## Check that module boundaries are respected
	uv run tach check

.PHONY: tach.show
tach.show: ## Generate graph of allowed architecture
	uv run tach show --mermaid -o reports/tach_module_graph.mmd

.PHONY: tach.watch
tach.watch: ## Watch tach check errors during development
	watchexec -e py uv run tach check 2>&1 | grep -v "Skipped.*syntax error\|Command exited" || true

FIX ?= --fix
.PHONY: check.all
check.all: ## Run all static checks manually
	EXIT_CODE=0; \
	uv run ruff check $(FIX) || EXIT_CODE=1; \
	uv run pyrefly check || EXIT_CODE=1; \
	uv run mypy || EXIT_CODE=1; \
	uv run tach check || EXIT_CODE=1; \
	exit $$EXIT_CODE

.PHONY: check.watch
check.watch: ## Run all static checks in watch mode
	#watchexec -e py 'clear && make check.all FIX=""'
	watchexec -e py 'clear && make check.all'

.PHONY: lefthook.install
lefthook.install: ## Install pre-commit hooks
	uv run lefthook install

.PHONY: lefthook.command
lefthook.command: ## Run single commit-msg command (example lint)
	uv run lefthook run commit-msg --commands lint

.PHONY: lefthook.run
lefthook.run: ## Run commit-msg hook
	uv run lefthook run commit-msg


# -------------------------------------------
# Development
# -------------------------------------------

.PHONY: deps.sync
deps.sync:
	uv sync --extra attrs --group docs


# -------------------------------------------
# Docker
# -------------------------------------------

PROJECT_NAME = fast-ddd
.PHONY: docker.up ## Start development docker stack
docker.up:
	docker compose -p ${PROJECT_NAME} up --wait -d

.PHONY: docker.down
docker.down:
	docker compose -p ${PROJECT_NAME} down

.PHONY: docker.clean
docker.clean: ## Stop containers and remove volumes (destructive)
	docker compose -p ${PROJECT_NAME} down --volumes

.PHONY: docker.recreate
docker.recreate: docker.clean docker.up ## Remove old stack (incl. volumes) and start new Docker stack (destructieve) with no dependencies
