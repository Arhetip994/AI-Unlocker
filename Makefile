SHELL := /bin/sh
PREFIX := $(HOME)/.local/lib/agy-hub-cleanup
UNITS := $(HOME)/.config/systemd/user
APPLICATIONS := $(HOME)/.local/share/applications

.PHONY: help test install
help:
	@echo 'make test     Run tests with disposable processes'
	@echo 'make install  Install per-user tools and units without starting a timer'
	@echo 'make panel    Open the Linux maintenance panel'

test:
	cd hub-cleanup && /usr/bin/python3 -B -m unittest -v
	cd hub-cleanup && systemd-analyze --user verify "$$PWD/agy-hub-cleanup.service" "$$PWD/agy-hub-cleanup.timer"

install:
	@/usr/bin/python3 -I -B -c 'from os import pidfd_open; from signal import pidfd_send_signal'
	install -Dm 644 -t "$(DESTDIR)$(PREFIX)" hub-cleanup/cleanup.py hub-cleanup/doctor.py hub-cleanup/manager.py hub-cleanup/panel.py
	install -Dm 644 -t "$(DESTDIR)$(UNITS)" hub-cleanup/agy-hub-cleanup.service hub-cleanup/agy-hub-cleanup.timer
	install -Dm 644 -t "$(DESTDIR)$(APPLICATIONS)" ai-unlocker-maintenance.desktop

.PHONY: panel
panel:
	/usr/bin/python3 -I -B hub-cleanup/panel.py
