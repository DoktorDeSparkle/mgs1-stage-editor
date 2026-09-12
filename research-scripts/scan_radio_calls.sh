#!/bin/bash
# Scan STAGE.DIR (disk 1 only) for radio call references across all versions
# Radio calls reference RADIO.DAT which is the same on both disks

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Override with: BUILD_SRC=/path/to/build-src ./scan_*.sh
BUILD_SRC="${BUILD_SRC:-$(cd "$SCRIPT_DIR/../../mgs1-undub/build-src" 2>/dev/null && pwd)}"

if [ -z "$BUILD_SRC" ] || [ ! -d "$BUILD_SRC" ]; then
    echo "ERROR: build-src not found. Set BUILD_SRC to the directory holding"
    echo "       the <version>-<disk>/MGS/STAGE.DIR trees."
    exit 1
fi
OUT_DIR="$SCRIPT_DIR/scan_results"

mkdir -p "$OUT_DIR"

for version in jpn usa integral; do
    STAGE="$BUILD_SRC/${version}-d1/MGS/STAGE.DIR"

    if [ ! -f "$STAGE" ]; then
        echo "SKIP: $STAGE not found"
        continue
    fi

    echo "=== Scanning radio calls: ${version}-d1 ==="

    EXTRA_ARGS=""
    if [ "$version" = "integral" ]; then
        EXTRA_ARGS="--integral"
    fi

    python3 "$SCRIPT_DIR/mgs_stage_calls.py" "$STAGE" \
        --json "$OUT_DIR/radio_calls_${version}.json" \
        $EXTRA_ARGS \
        > "$OUT_DIR/radio_calls_${version}.txt" 2>&1

    echo "  -> $OUT_DIR/radio_calls_${version}.txt"
    echo "  -> $OUT_DIR/radio_calls_${version}.json"
done

echo "Done."
