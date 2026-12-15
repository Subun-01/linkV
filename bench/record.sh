#!/usr/bin/env bash
# Record the benchmark phrases with YOUR microphone (about 10 minutes for all 60).
#   ./bench/record.sh            record every phrase that has no WAV yet (safe to stop and resume)
#   ./bench/record.sh 17 18      (re)record only these ids
# For each phrase: read the sentence on screen, press Enter, SPEAK, press Enter. Speak normally,
# the way you would at your desk. Files: bench/wavs/NNN.wav (16 kHz, mono, 16-bit).
cd "$(dirname "$0")" && mkdir -p wavs
ids="$*"
while IFS='|' read -r id text <&3; do
  f=$(printf 'wavs/%03d.wav' "$id")
  if [ -n "$ids" ]; then [[ " $ids " == *" $id "* ]] || continue; elif [ -e "$f" ]; then continue; fi
  echo; echo "[$id]  \"$text\""
  read -r -p "  Enter = start recording " </dev/tty
  pw-record --rate 16000 --channels 1 --format s16 "$f" & pid=$!
  read -r -p "  recording... Enter = stop " </dev/tty
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
done 3< <(python3 -c '
import json
d = json.load(open("utterances.json"))
for u in d["utterances"] + d["stt_only"]:
    print(u["id"], u["text"], sep="|")')
echo; echo "Done. Next: python bench/run_stt.py ggml-base.en.bin"
