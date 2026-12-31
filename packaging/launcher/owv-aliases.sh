#!/usr/bin/env bash
# Shell aliases for a packaged Open Web Vibes install: start, stop, watch, status.
#
# This file is the single source of the alias definitions. The launcher sources it when it is used
# as a library, and /etc/profile.d/openwebvibes.sh sources it for interactive login shells, so a
# fresh install has the same set without anyone editing their shell rc by hand.
#
# Deliberately left out: any alias that could reach a second instance. A packaged install is one
# instance, so there is no dev scope here, and a kill that sweeps by process name or by shared
# port is how a running instance gets taken down by accident. Everything that stops something
# goes through owv-kill.sh, which checks ownership, refuses targets outside its scope, and refuses
# to kill the instance the calling shell is standing inside. --force is the escape hatch, and it
# is the only way to get past that guard.

# Private to this file. It used to be OWV_LAUNCHER_DIR, the same name a user's own aliases
# read as ${OWV_LAUNCHER_DIR:-$HOME/...}. Setting it here (or in profile.d, which sources
# this) made that default never fire, so user aliases like owv-dev and kill-owv-dirty were
# silently redirected at the packaged launcher directory. Use a name nothing else claims and
# leave the environment as we found it.
_OWV_PKG_LAUNCHER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

shopt -s expand_aliases

# Alias-collision guard, the same principle the user-side owv.aliases file carries: an alias
# expands at PARSE time inside a sourced file, so a name defined here that is already an alias
# (or is about to be defined as a function by another rc file) can abort the whole source with
# "syntax error near unexpected token `('" and silently kill every definition after it. Observed
# 2026-12-13 on lp10, where this file's owv-status alias broke a user v1 aliases file that
# defines owv-status() {}. Unalias every name this file defines BEFORE defining it, so this file
# wins cleanly in every shell context, whether or not another alias set is present.
for _owv_pkg_guard in launch-owv owv owv-tmux kill-owv owv-kill kill-owv-dirty kill-owv-ui restart-owv owv-status log-owv tail-eng tail-owv; do
  unalias "$_owv_pkg_guard" 2>/dev/null || true
done

# start
alias launch-owv="bash $_OWV_PKG_LAUNCHER_DIR/owv.sh"
alias owv="bash $_OWV_PKG_LAUNCHER_DIR/owv.sh"
alias owv-tmux="tmux new-session -d -s owv \"bash $_OWV_PKG_LAUNCHER_DIR/owv.sh\""

# stop
alias kill-owv="bash $_OWV_PKG_LAUNCHER_DIR/owv-kill.sh"
# A second name for the same thing, because kill-owv can already be defined by the user's shell rc.
# profile.d runs before .bashrc for a login shell and does not run at all for a non-login
# interactive shell, so a packaged definition cannot be relied on to win. Measured on two machines
# where kill-owv still resolved to a stock launcher script. owv-kill is not a name anything else
# defines, so it is unambiguous.
alias owv-kill="bash $_OWV_PKG_LAUNCHER_DIR/owv-kill.sh"
alias kill-owv-dirty="bash $_OWV_PKG_LAUNCHER_DIR/owv-kill.sh --force"
alias kill-owv-ui="bash $_OWV_PKG_LAUNCHER_DIR/owv-kill.sh --ui-only"
alias restart-owv="bash $_OWV_PKG_LAUNCHER_DIR/owv-kill.sh && bash $_OWV_PKG_LAUNCHER_DIR/owv.sh"

# look
alias owv-status="bash $_OWV_PKG_LAUNCHER_DIR/owv-status.sh"

# watch. log-oui renamed to log-owv, and the tails now point at the sinks this launcher actually
# writes. The stock alias named three files and this launcher only ever fed one of them, so two
# thirds of it showed stale content from days ago.
alias log-owv='state="${XDG_STATE_HOME:-$HOME/.local/state}/openwebvibes"; tail -F "$HOME/Documents/openwebui.log" "$HOME/Documents/engine.log" "$HOME/Documents/llama.log" "$state/openwebvibes.log" "$state/backend.log" 2>/dev/null'
alias tail-eng='state="${XDG_STATE_HOME:-$HOME/.local/state}/openwebvibes"; tail -F "$HOME/Documents/engine.log" "$HOME/Documents/llama.log" "$state/backend.log" "$state/open-terminal.log" 2>/dev/null'
alias tail-owv='state="${XDG_STATE_HOME:-$HOME/.local/state}/openwebvibes"; tail -F "$state/openwebvibes.log" "$state/backend.log" "$state/open-terminal.log" 2>/dev/null'
