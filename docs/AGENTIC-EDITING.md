# Agentic Text-Based Editing (A-Roll)

Cut long interview/A-roll footage by editing **text**, not a timeline. An LLM reads
the transcript, decides which passages to keep, and the edit is assembled
automatically — driven entirely by the spoken words.

## Prerequisites
- DaVinci Resolve **Studio** (for the built-in transcription) — this is the default
  transcription engine. Quality is on par with whisper for this workflow and it
  outputs word-level subtitles **directly in timeline frames** (no audio render,
  no model download, no source/multicam offset mapping).
- The A-roll assembled on a timeline (multicam is fine).

## The loop

### 1. Transcribe (1 click, in Resolve)
Timeline menu → **Create Subtitles from Audio** → word-level subtitles land on a
subtitle track, timed in timeline frames.

### 2. Read the transcript
```
subtitle  action=export  track_index=1
  → { entries: [{ index, text, start_frame, end_frame }], srt_path, count }
```
The agent now has every word with its absolute timeline frame — the decision surface.

### 3. Clean up (LLM)
The agent reads the transcript, fixes obvious ASR errors from context (product names,
company names and technical terms are where ASR fails most), and flags anything it is
unsure about for a human. Push corrections back (optional, for on-screen captions):
```
subtitle  action=edit_text  track_index=1  texts=[<corrected words 1:1>]
   # or action=replace with new {text,start_frame,end_frame} entries
```
Edits go through a delete→ImportMedia(SRT)→AppendToTimeline round-trip because
Resolve can't mutate subtitle items directly. Import happens **before** delete, so a
failed round-trip never loses the originals. Only the FIRST subtitle track is
reliably editable (AppendToTimeline ignores trackIndex).

### 4. Select what to keep (LLM)
Given an edit brief ("cut the ums and tangents, keep the strongest soundbites about
X, tighten to ~90s"), the agent chooses passages and expresses them as keep-ranges
in **absolute timeline frames** taken from the transcript entries:
```
keep_ranges = [ { tl_start, tl_end }, ... ]   # in order
```

### 5. Execute the cut (keystone)
```
edit_from_transcript  keep_ranges=[...]  timeline_name="TEXT CUT"
  → new timeline containing only the kept passages
```
Each range is mapped back to its source clip(s) via the current timeline items
(`GetSourceStartFrame`), so it works across cuts, reorders and **multicam** sources.
A range spanning several timeline items is split into the matching source segments
automatically.

### 6. Review & iterate
Open the new timeline, watch, refine the ranges, re-run on a new name. Because the
whole edit is text → ranges, it is deterministic, repeatable and diffable.

## Fallback: whisper (no Studio / need confidence / raw files)
If DaVinci's engine isn't available, or you want per-word confidence scores or to
transcribe raw files outside Resolve, use the local whisper path instead of steps
1–2:
```
timeline_transcript  model="large-v3"   # renders timeline audio (Audio Only preset),
                                         # transcribes, maps words to timeline frames
whisper  action=flag_review             # low-confidence words for the human/LLM pass
```
Then continue from step 3 (`edit_from_transcript` is the same keystone).

## Tools used
`subtitle` (export / edit_text / replace) · `edit_from_transcript` · `assemble` /
`rough_cut` (clip-based variants) · `timeline_transcript` + `whisper` (fallback) ·
`cut_points` (silence-based clean cut candidates).
