#!/usr/bin/env bash
# Run the test files side by side, each with its own database. Usage: bash scripts/test.sh
cd "$(dirname "$0")/.." || exit 1
logs=$(mktemp -d)
for file in tests/test_*.py; do
  name=$(basename "$file" .py)
  (TEST_DB_NAME="twiggy_$name" uv run pytest -q -p no:cacheprovider "$file" >"$logs/$name" 2>&1; echo $? >"$logs/$name.exit") &
done
wait
failed=0
for exit_file in "$logs"/*.exit; do
  log=${exit_file%.exit}
  if [ "$(cat "$exit_file")" = 0 ]; then echo "$(basename "$log"): $(tail -1 "$log")"; else cat "$log"; failed=1; fi
done
exit $failed
