.DEFAULT_GOAL := all
.DELETE_ON_ERROR:

-include .env

WUV ?= $(wuv)
UV_RUN_FLAGS ?=
ZIP ?= 7z a -tzip -mx=1 -mmt=on
RSYNC ?= rsync
SYNC_DEST ?=

windows_uv = $(if $(strip $(WUV)),"$(WUV)",$(error WUV is not set. Set the Windows uv.exe path in .env))
main_file_name := sdvx_helper
project_name := sdvx_helper
target := $(project_name)/.built
target_zip := $(project_name).zip
webhook_settings := build/jacket_webhooks.env
srcs := $(wildcard *.py *.pyw src/*.py misc/*.py)
assets := $(wildcard template/* template/thumbnails/*.png resources/*)

.PHONY: all top build-sync test run edit dist clean

all top: $(target_zip)

$(target_zip): $(target)
	@rm -f "$@"
	$(ZIP) "$@" "$(project_name)"

# 成功したビルドだけをキャッシュし、ZIPと同期で共用する。
$(target): Makefile $(srcs) $(assets) version.txt pyproject.toml uv.lock .python-version $(wildcard .env)
	@rm -rf "$(project_name)"
	$(windows_uv) run $(UV_RUN_FLAGS) setup.py build
	@rm -f $(project_name)/lib/PySide6/Qt6WebEngine*.dll
	@rm -rf "$(project_name)/log"
	@rm -f $(project_name)/*.json
	@touch "$(target)"

build-sync:
	@test -n "$(strip $(SYNC_DEST))" || { echo "SYNC_DEST に同期先の親ディレクトリを指定してください (.env)。" >&2; exit 1; }
	+$(MAKE) all
	@$(windows_uv) run $(UV_RUN_FLAGS) python -m src.jacket_webhook_config
	@mkdir -p -- "$(SYNC_DEST)"
	$(RSYNC) -av --exclude='/.built' -- "$(project_name)/" "$(SYNC_DEST)/$(project_name)/"
	$(RSYNC) -a -- "$(webhook_settings)" "$(SYNC_DEST)/$(project_name)/"

test:
	$(windows_uv) run $(UV_RUN_FLAGS) python -B -m unittest discover -s misc

run:
	$(windows_uv) run $(UV_RUN_FLAGS) python "$(main_file_name).pyw"

edit:
	$(windows_uv) run -m misc.manage_db --gui

dist:
	@cp -a html to_bin/
	@cp -a version.txt to_bin/
	@cp -a $(project_name)/*.exe to_bin/

clean:
	@rm -f "$(target)"
	@rm -rf __pycache__
