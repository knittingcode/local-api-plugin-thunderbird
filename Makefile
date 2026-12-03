PYTHON ?= python3
SDK ?= ../local-api-sdk
ENGINE ?= local-api
DEST ?= dist
BRIDGE_DIR ?= $(XDG_RUNTIME_DIR)/local-api-thunderbird
DATA_HOME ?= $(if $(XDG_DATA_HOME),$(XDG_DATA_HOME),$(HOME)/.local/share)
ARGS ?=

.PHONY: build package test integration lint install upgrade rollback diagnose uninstall
build package:
	$(PYTHON) build.py "$(DEST)" --sdk "$(SDK)" --bridge-dir "$(BRIDGE_DIR)" --token-file "$(DATA_HOME)/local-api-thunderbird/bridge-token"

test:
	PYTHONPATH="$(SDK)" $(PYTHON) -m unittest -v
	for script in tests/*.test.cjs; do node "$$script" || exit; done

integration:
	PYTHONPATH=".:$(SDK)" $(PYTHON) tests/e2e.py "$(ENGINE)" "$(SDK)"

lint:
	$(PYTHON) -m compileall -q *.py tests
	$(PYTHON) -m json.tool openapi.json >/dev/null
	$(PYTHON) -m json.tool extension/manifest.json >/dev/null
	for script in extension/*.js tests/*.cjs; do node --check "$$script" || exit; done

install upgrade rollback diagnose uninstall:
	$(PYTHON) install.py $@ "$(DEST)" --sdk "$(SDK)" --engine "$(ENGINE)" $(ARGS)

.PHONY: release
release:
	$(PYTHON) release.py "$(if $(filter dist,$(DEST)),release-dist,$(DEST))" --sdk "$(SDK)"
