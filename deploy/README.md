# Deploying on a Raspberry Pi (or any Linux box)

1. Copy the project to `~/blendbot`, then `python3 -m venv .venv && .venv/bin/pip install .`
2. Create `~/.config/blendbot/env` with `chmod 600` (see the main README for the variables).
3. Copy the three unit files here to `~/.config/systemd/user/`, then
   `systemctl --user daemon-reload && systemctl --user enable --now blendbot.service blendbot-backup.timer`
4. `loginctl enable-linger $USER` so user units start at boot without a login.

Logs: `journalctl --user -u blendbot -f`. Backups: `~/.blendbot/backups/` (newest 14 kept).
