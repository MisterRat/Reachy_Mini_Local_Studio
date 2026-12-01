# Reachy Mini daemon swap

Switches a **Reachy Mini Wireless** between Pollen's official daemon and the
local-first fork ([MisterRat/reachy_mini](https://github.com/MisterRat/reachy_mini)),
and back, safely.

Download `reachy-daemon-swap.exe` from the latest `daemon-swap-v*` release (or
the latest run of the *Daemon swap tool* workflow), double-click it, and follow
the menu:

```
Robot address [reachy-mini.local]:
SSH user [pollen]:
SSH password [root]:

Installed now: Pollen official 1.15.0 (PyPI)
  1) Install the local-first fork (no cloud, no telemetry)
  2) Go back to Pollen's official daemon
  3) Roll back to a backup
  4) Delete old backups
  q) Quit
```

The defaults are the ones from Pollen's documentation (`ssh pollen@reachy-mini.local`,
password `root`).

## What it does, every time

1. **Checks**: connects over SSH, confirms it's a Reachy Mini Wireless, checks free space,
   and that the robot can reach GitHub / PyPI to download the new daemon.
2. **Backs up** the whole daemon environment (`/venvs/mini_daemon`) to
   `~/daemon-swap/backup-<date>/` on the robot.
3. **Installs** the fork from GitHub, or Pollen's release from PyPI, the same way the
   robot's own updater does; the apps environment gets the matching SDK.
4. **Restarts** the daemon and **verifies** it answers and runs what was installed.
5. **If anything fails** after the backup, it restores the backup, restarts and verifies
   again, so the robot ends up exactly as it was.

The factory recovery partition (`/restore`) is never touched.

Once the fork is installed, its offline mode blocks the robot's built-in *Update* button
(which would silently put Pollen's daemon back); use this tool to switch instead.

## Command line

```
reachy-daemon-swap status   --host 192.168.1.50
reachy-daemon-swap fork     --host 192.168.1.50 [--ref main] [-y]
reachy-daemon-swap pollen   --host 192.168.1.50 [--version 1.15.0] [-y]
reachy-daemon-swap rollback --host 192.168.1.50 [-y]     # newest backup
reachy-daemon-swap backups  --host 192.168.1.50
```

The password comes from `--password`, `$REACHY_SSH_PASSWORD`, or a prompt. A log is
written to `reachy-daemon-swap.log` in the current folder.

On macOS/Linux run it with Python: `pip install paramiko && python reachy_daemon_swap.py`.

## Testing

`tests/setup_fake_robot.sh` (Linux, as root) builds a fake robot: SSH on port 2222,
the robot's venv layout, a passwordless `systemctl restart` shim with a stand-in
daemon, a local package index and a fake fork with a `broken` branch. Then:

```
export REACHY_SWAP_INSTALL_ARGS="--no-index --find-links /srv/index" REACHY_SSH_PASSWORD=root
python reachy_daemon_swap.py fork --host 127.0.0.1 --port 2222 --repo file://localhost/srv/fork.git -y
python reachy_daemon_swap.py fork --host 127.0.0.1 --port 2222 --repo file://localhost/srv/fork.git --ref broken -y  # rolls back
python reachy_daemon_swap.py pollen --host 127.0.0.1 --port 2222 --version 1.1.0 -y
python reachy_daemon_swap.py rollback --host 127.0.0.1 --port 2222 -y
```
