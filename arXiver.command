#!/bin/sh
# macOS launcher for arXiver: double-click it in Finder.  With no arguments
# it shows the menu; any arguments are passed on.
DIR=$(cd "$(dirname "$0")" && pwd)

UV=$(command -v uv 2>/dev/null)
for candidate in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv "$HOME/.cargo/bin/uv"; do
    [ -n "$UV" ] && break
    [ -x "$candidate" ] && UV=$candidate
done

if [ -z "$UV" ]; then
    echo
    echo "arXiver needs a small free tool called uv, which is not installed yet."
    echo "Copy this line, paste it here, press Return, then start arXiver again:"
    echo
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo
    exit 1
fi

"$UV" run --script "$DIR/arxiver.py" "$@"
STATUS=$?
if [ $# -eq 0 ]; then
    echo
    echo "You can close this window."
fi
exit $STATUS
