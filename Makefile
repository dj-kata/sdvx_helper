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
target_zip := $(project_name).zip

.PHONY: all top $(target_zip) build-sync test run edit dist clean

all top: $(target_zip)

# Always freeze into a fresh stage. The previous runtime folder and public
# ZIP are not inputs, even when they contain a legacy .built stamp.
# Create the stage beside the ZIP so the final rename is on one filesystem.
$(target_zip) build-sync dist:
	@set -eu; \
	if [ "$@" = build-sync ] && [ -z "$(strip $(SYNC_DEST))" ]; then \
		echo "SYNC_DEST に同期先の親ディレクトリを指定してください (.env)。" >&2; exit 1; \
	fi; \
	stage=$$(mktemp -d .sdvx-package.XXXXXX); \
	trap 'rm -rf -- "$$stage"' EXIT; \
	trap 'exit 1' HUP INT TERM; \
	app="$$stage/$(project_name)"; \
	$(windows_uv) run $(UV_RUN_FLAGS) setup.py build_exe --build-exe="$$app"; \
	rm -f "$$app"/lib/PySide6/Qt6WebEngine*.dll; \
	(cd "$$stage" && $(ZIP) "$(target_zip)" "$(project_name)"); \
	test -s "$$stage/$(target_zip)"; \
	if [ "$@" = build-sync ]; then \
		mkdir -p -- "$(SYNC_DEST)/$(project_name)"; \
		$(RSYNC) -av -- "$$app/" "$(SYNC_DEST)/$(project_name)/"; \
		if ! cmp -s "$$app/play-score-calibration.json" "$(SYNC_DEST)/$(project_name)/play-score-calibration.json"; then \
			$(RSYNC) -av --checksum -- "$$app/play-score-calibration.json" "$(SYNC_DEST)/$(project_name)/"; \
			cmp -s "$$app/play-score-calibration.json" "$(SYNC_DEST)/$(project_name)/play-score-calibration.json"; \
		fi; \
	elif [ "$@" = dist ]; then \
		mkdir -p to_bin; \
		cp -a "$$app/." to_bin/; \
	fi; \
	mv -fT -- "$$stage/$(target_zip)" "$(target_zip)"

test:
	$(windows_uv) run $(UV_RUN_FLAGS) python -B -m unittest discover -s misc

run:
	$(windows_uv) run $(UV_RUN_FLAGS) python "$(main_file_name).pyw"

edit:
	$(windows_uv) run -m misc.manage_db --gui

clean:
	@rm -rf __pycache__
