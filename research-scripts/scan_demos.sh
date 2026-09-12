#!/bin/bash
# Scan STAGE.DIR for demo references across all versions, both disks
# Demos are per-disk so we need to scan each disk separately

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
    for disk in d1 d2; do
        STAGE="$BUILD_SRC/${version}-${disk}/MGS/STAGE.DIR"

        if [ ! -f "$STAGE" ]; then
            echo "SKIP: $STAGE not found"
            continue
        fi

        echo "=== Scanning demos: ${version}-${disk} ==="

        python3 "$SCRIPT_DIR/mgs_stage_demos.py" "$STAGE" \
            --json "$OUT_DIR/demos_${version}_${disk}.json" \
            > "$OUT_DIR/demos_${version}_${disk}.txt" 2>&1

        echo "  -> $OUT_DIR/demos_${version}_${disk}.txt"
        echo "  -> $OUT_DIR/demos_${version}_${disk}.json"
    done
done

echo "Done."
