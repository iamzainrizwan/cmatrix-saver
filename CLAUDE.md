# CLAUDE.md

Guidance for Claude Code in this repo. Public repo that runs only on Zain's machine: commit and push
straight to main, no PRs or worktree branches left behind.

## Install and layout

- `install.sh` copies the scripts to `~/.local/bin` unless run as `./install.sh --link`. Re-run the
  installer after changes, or keep the link install.
- Scenes live in `scenes/`; files starting with `_` are skipped. `best.json` is in
  `~/.local/state/cmatrix-saver/`. CI runs shellcheck.
- Claude-session notices are a pluggable source (`sources/`) shown in a top strip. The calendar source
  reads GNOME's Evolution data server; Scientia ICS titles are shortened codes, so the full module name
  comes from the Description line and the room from location. Google-subscribed URL calendars do not
  sync to GNOME.
- Keys that change the background apply to every monitor; `t` and `?` act on the primary monitor.

- **Desk mode** (`cmatrix-saver desk`, README "Desk"): `cmatrix-saver-desk` builds a tmux grid of
  panels from `desk.toml`, computing tmux's layout string itself (`select-layout`) so the shares hold at
  any size; the `client-resized` hook lays it out again. Panels are executables in `panels/`
  (`_panel.py` is the Python base, built on `scenes/_scene.py`'s buffer). Focus handling lives in the
  redline extension (`desk.js`, D-Bus `io.github.iamzainrizwan.Redline.Desk`). The idle saver simply
  covers the desk's monitor; Zain may want his own saver edits for that hand-off.
- `cmatrix-saver-xwin` places windows on their monitor and fades them (`_NET_WM_WINDOW_OPACITY`, the
  whole window, text included). Test GUI changes with `bin/desk-test` (headless shell, fake systemd so
  XWayland starts), never on the live monitors.
- A copy install (`./install.sh`, the default) puts scenes, sources and panels in `~/.config/cmatrix-saver/`,
  and those override the repo's: re-run the installer before testing the desk from the repo, or you're
  looking at the old panels.
- Panel toggles (btop-style keys, `[keys]` in `desk.toml`) park hidden panes in their own tmux windows
  (`break-pane` / `join-pane`), then `swap-pane` them into the order `select-layout` fills its cells in.
- `pgrep -f` patterns for the windows are anchored to `kitty`: a bare `--class cmatrix-saver` also
  matches any shell whose command line mentions it.

## Style

- Red and grey, small green accents allowed. No emoji indicators: charging state is green `BAT n%` text.
- Notice labels line up flush-left with the valhalla host label.
- Every scene dissolves and restarts on its own, and shows a score where it makes sense.

## Gotchas

- Pipes runs `tput reset` at the limit and blanks in one frame. Fix: `-r 0` plus a scripted dissolve
  wipe of about 1.3 s.
- tmux 3.4 does not support `pane-border-lines spaces`; use `simple`.
