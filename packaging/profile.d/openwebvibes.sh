# Interactive shells only. Aliases do not expand in a non-interactive shell, so sourcing this from
# a script would define them and then fail to use them.
if [[ -n "$BASH_VERSION" && $- == *i* ]]; then
    # Use a PRIVATE variable. This used to set OWV_LAUNCHER_DIR, which is the same name a
    # user's own launcher aliases read as `${OWV_LAUNCHER_DIR:-$HOME/...}`. Because
    # profile.d is sourced first, the default never fired and every user alias that keys on
    # that name was redirected at the package launcher directory (owv-dev, owv-strata,
    # owv-connections, kill-owv-dirty ...). A package script has no business claiming a
    # variable name that user configuration depends on, so the packaged path is private here
    # and nothing is left behind in the interactive shell.
    if [[ -f /usr/lib/openwebvibes/launcher/owv-aliases.sh ]]; then
        source /usr/lib/openwebvibes/launcher/owv-aliases.sh
    fi
fi
