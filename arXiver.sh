#!/bin/sh
# Linux launcher for arXiver.  With no arguments it shows the menu; any
# arguments are passed on (for example: ./arXiver.sh run --dry-run).
DIR=$(cd "$(dirname "$0")" && pwd)

UV=$(command -v uv 2>/dev/null)
for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /usr/local/bin/uv; do
    [ -n "$UV" ] && break
    [ -x "$candidate" ] && UV=$candidate
done

if [ -z "$UV" ]; then
    echo
    echo "arXiver needs a small free tool called uv, which is not installed yet."
    echo "Install it with this command, then start arXiver again:"
    echo
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo
    exit 1
fi

exec "$UV" run --script "$DIR/arxiver.py" "$@"
