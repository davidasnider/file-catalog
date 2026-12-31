# Installs what the app needs. `uv sync` covers only the Python packages.

# Homebrew no longer has antiword. The app uses textutil, which macOS includes.
BREW_PACKAGES := libmagic libpst mdbtools sevenzip tesseract
APT_PACKAGES := 7zip antiword libmagic1 mdbtools pst-utils tesseract-ocr
PROGRAMS := mdb-export readpst tesseract

OS := $(shell uname -s)
APT := $(wildcard /usr/bin/apt-get)

.DEFAULT_GOAL := help
.PHONY: help install install-system install-python check-system

help:
	@echo "make install         Install the system programs and Python packages"
	@echo "make install-system  Install only the system programs"
	@echo "make install-python  Install only the Python packages"
	@echo "make check-system    Say which system programs are missing"

install: install-system install-python check-system

install-system:
ifeq ($(OS),Darwin)
	HOMEBREW_NO_INSTALL_UPGRADE=1 brew install $(BREW_PACKAGES)
else ifneq ($(APT),)
	sudo apt-get update
	sudo apt-get install -y $(APT_PACKAGES)
else
	@echo "No Homebrew or apt-get here. Install these yourself: $(APT_PACKAGES)" >&2
	@exit 1
endif

install-python:
	uv sync --all-extras --dev

# A missing program affects only some file types, so this warns and doesn't fail.
check-system:
	@for program in $(PROGRAMS); do \
		command -v $$program >/dev/null || echo "Missing: $$program"; \
	done
	@command -v 7zz >/dev/null || command -v 7z >/dev/null || echo "Missing: 7-Zip"
	@command -v antiword >/dev/null || command -v textutil >/dev/null || echo "Missing: antiword"
