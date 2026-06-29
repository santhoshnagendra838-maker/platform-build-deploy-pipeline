PYTHON ?= python3
SCRIPT := upload_to_ssm.py

# Defaults (override at runtime, e.g. make dry-run FILE=env.yaml ENV=staging APP=myapp)
FILE ?= env.yaml
ENV ?= staging
APP ?= myapp
REGION ?= us-east-2

.PHONY: help install compile validate dry-run push list list-html list-html-secrets

help:
	@echo "Targets:"
	@echo "  make install                      # Install Python dependencies"
	@echo "  make compile                      # Compile check script"
	@echo "  make validate FILE=.. ENV=.. APP=.. [REGION=..]"
	@echo "  make dry-run  FILE=.. ENV=.. APP=.. [REGION=..]"
	@echo "  make push     FILE=.. ENV=.. APP=.. [REGION=..]"
	@echo "  make list     ENV=.. APP=.. [REGION=..]"
	@echo "  make list-html ENV=.. APP=.. [REGION=..]"
	@echo "  make list-html-secrets ENV=.. APP=.. [REGION=..]"

install:
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install pyyaml boto3

compile:
	$(PYTHON) -m py_compile $(SCRIPT)

validate:
	$(PYTHON) $(SCRIPT) push -f $(FILE) -e $(ENV) -a $(APP) -r $(REGION) --validate-only

dry-run:
	$(PYTHON) $(SCRIPT) push -f $(FILE) -e $(ENV) -a $(APP) -r $(REGION) --dry-run

push:
	$(PYTHON) $(SCRIPT) push -f $(FILE) -e $(ENV) -a $(APP) -r $(REGION)

list:
	$(PYTHON) $(SCRIPT) list -e $(ENV) -a $(APP) -r $(REGION)

list-html:
	$(PYTHON) $(SCRIPT) list -e $(ENV) -a $(APP) -r $(REGION) --html

list-html-secrets:
	$(PYTHON) $(SCRIPT) list -e $(ENV) -a $(APP) -r $(REGION) --html --show-secrets
