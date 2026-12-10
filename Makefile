-include .env

WUV ?= $(wuv)

ifeq ($(strip $(WUV)),)
$(error WUV is not set. Copy .env.sample to .env and set WUV=/mnt/c/Users/<user>/.local/bin/uv.exe)
endif

main_file_name=sdvx_helper
project_name=sdvx_helper
target=$(project_name)/.built  # timestampファイルにすることで連続でmakeできないように対策
target_zip=$(project_name).zip
srcs=$(wildcard *.py) $(wildcard *.pyw) $(wildcard src/*.py) $(wildcard misc/*.py)
html_files=$(wildcard template/*.html)
version=$(shell head -n1 version.txt)
UV_RUN_FLAGS ?=
ZIP ?= 7z a -tzip -mx=1 -mmt=on

# all: $(target_zip)
top: $(target_zip)
all: $(target_zip)

$(target_zip): $(target)
	@rm -rf $(target_zip)
	@rm -rf $(project_name)/log
	@rm -rf $(project_name)/*.json
	@$(ZIP) $(target_zip) $(project_name)

$(target): $(srcs) $(html_files) version.txt pyproject.toml uv.lock .python-version $(wildcard .env)
	@rm -rf $(project_name)
	@$(WUV) run $(UV_RUN_FLAGS) setup.py build
	@echo "不要なファイルを削除中..."

# 	# Tcl/Tk関連
# 	@rm -rf $(project_name)/share/tcl8.6/tzdata
# 	@rm -rf $(project_name)/share/tcl8.6/msgs
# 	@rm -rf $(project_name)/share/tk8.6/msgs
# 	@rm -rf $(project_name)/share/tcl8.6/encoding  # ASCIIとUTF-8以外不要なら
# 	# Qt DLL
	@rm -f $(project_name)/lib/PySide6/Qt6WebEngine*.dll 2>/dev/null || true

# 	# Python関連
# 	@find $(project_name) -name "*.pyc" -delete
# 	@find $(project_name) -name "__pycache__" -type d -delete
# 	@find $(project_name) -name "*.pyo" -delete
# 	# テスト/ドキュメント
# 	@find $(project_name) -type d -name "test" -exec rm -rf {} + 2>/dev/null || true
# 	@find $(project_name) -type d -name "tests" -exec rm -rf {} + 2>/dev/null || true
	@touch $(target)

dist: 
	@cp -a html to_bin/
	@cp -a version.txt to_bin/
	@cp -a $(project_name)/*.exe to_bin/

clean:
	@rm -rf $(target)
	@rm -rf __pycache__

test:
	@$(WUV) run $(UV_RUN_FLAGS) python $(main_file_name).pyw

edit:
	@$(WUV) run -m misc.manage_db --gui
