#!/usr/bin/env bash
set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

# Detect hatchling (lighter than hatch; no extra uv dependency)
HATCHLING_BIN=""
if command -v hatchling >/dev/null 2>&1; then
    HATCHLING_BIN="hatchling"
elif [ -f "$ROOT_DIR/.venv/bin/hatchling" ]; then
    HATCHLING_BIN="$ROOT_DIR/.venv/bin/hatchling"
else
    echo "[!] 'hatchling' not found. Installing hatchling..."
    pip install hatchling >/dev/null 2>&1 || uv pip install hatchling >/dev/null 2>&1
    HATCHLING_BIN="hatchling"
fi

mkdir -p "$ROOT_DIR/release"
rm -f "$ROOT_DIR/release/"*.whl

echo "=== Building any-watch-cli packages ==="
for pkg in any-watch-core any-watch-flix any-watch-anime any-watch-drama any-watch-web any-watch; do
    echo "[+] Building $pkg..."
    (cd "$ROOT_DIR/packages/$pkg" && rm -rf dist && "$HATCHLING_BIN" build -t wheel > /dev/null && mv dist/*.whl "$ROOT_DIR/release/")
done

echo ""
echo "[✓] Successfully built wheels in release/:"
ls -lh "$ROOT_DIR/release"
