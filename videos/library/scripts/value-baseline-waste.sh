#!/usr/bin/env bash
# Record the "baseline waste" clip: a replay of one real value-benchmark transcript (arm A or C)
# showing each agent hitting the same run-time quirk. Usage:
#   MUSIC_PY=<launch repo>/videos/story-kit/music.py value-baseline-waste.sh <run_id>
#   (run from the repo root; needs proof/value/results/baseline/raw)
set -euo pipefail
PY="${PY:-python3.12}"
RUN="$1"
RAW="proof/value/results/baseline/raw/$RUN"
OUT="videos/library"
NAME="value-baseline-waste"
TASK="$("$PY" -c "import json,sys; print(json.load(open('$RAW/result.json'))['task'])")"
QUIRKS="$("$PY" -c "import tomllib,json; t={x['id']:x for x in tomllib.load(open('proof/value/tasks.toml','rb'))['task']}; print(json.dumps(t['$TASK']['quirks']))")"
ARM="$("$PY" -c "import json; print(json.load(open('$RAW/result.json'))['arm'])")"
DATE="$("$PY" -c "import json; print(json.load(open('$RAW/result.json'))['started'][:10])")"
TITLE="Value benchmark baseline, arm $ARM (no shared memory), ticket $TASK, run $RUN, $DATE. Claude Code 2.1.353, Sonnet 4.6, lead + 3 subagents, synthetic repo."
[ "$ARM" = C ] && TITLE="${TITLE/no shared memory/335 lessons in CLAUDE.md, none about this quirk}"
asciinema rec --headless --overwrite --window-size 120x34 \
  -c "$PY videos/library/scripts/replay_transcript.py $RAW/stream.jsonl --title '$TITLE' --quirks '$QUIRKS'" \
  "$OUT/$NAME.cast"
DUR="$("$PY" -c "import json; l=open('$OUT/$NAME.cast').read().splitlines(); t=0
for x in l[1:]:
  e=json.loads(x); t+=e[0]
print(round(t+1.5,2))")"
printf '{"levels": [[0, 0], [8, 1]], "end": %s}\n' "$("$PY" -c "print(max(0.0, $DUR - 6))")" > /private/tmp/kkvb/music-plan.json
uv run --quiet --with numpy --with scipy python "${MUSIC_PY:?set MUSIC_PY to the launch repo story-kit music.py}" \
  --out /private/tmp/kkvb/value-waste-music.wav --duration "$DUR" --plan /private/tmp/kkvb/music-plan.json
uv run --quiet --with pyte --with pillow python videos/library/scripts/render_cast.py \
  "$OUT/$NAME.cast" "$OUT/$NAME.mp4" --audio /private/tmp/kkvb/value-waste-music.wav
echo "duration ${DUR}s"
