# Resolve Playbook: what works, what doesn't, how we do it

Read this BEFORE scripting DaVinci Resolve. Every entry here was learned the hard way.
Add to it whenever a session discovers something new (keep it short, keep it generic,
no client names: this repo is public).

## 0. Ground rules

- **Look before you change.** Dump the timeline structure first (tracks, items, start/end,
  left offsets, enabled state, track names). Most projects follow a pattern you can exploit.
- **Back up before you rewrite a timeline:** `timeline.DuplicateTimeline(name + " (BACKUP ...)")`.
  The duplicate lands in the folder of the source timeline, move it with
  `mediaPool.MoveClips([timelineMPI], folder)`.
- **Verify after every write** by re-reading items and comparing to the plan (start, end,
  left offset, media pool item). Don't trust return values alone.
- **No renders without an explicit go** from the user (also no test/preview renders).
- **Never delete/overwrite production files** (Scripts/Utility etc.) without permission.
- Do the whole change in ONE scripted pass per timeline, check, then the next timeline.

## 1. Which tool

| Need | Use |
|---|---|
| Normal API work | `execute_resolve_code` (our MCP, has `os`, can write files) |
| Sandboxed quick reads | `DaVinci_Resolve__run_script` (official MCP, no `os`/files, 60 s max) |
| What's new in the API | `DaVinci_Resolve__get_whats_new` / `search_scripting_api` (Resolve adds API often) |
| Outside MCP | external Python with Resolve env vars |

Gotchas: `Timeline` has no `GetStart()` (use `GetStartFrame()`), `TimelineItem.GetSourceStartFrame`
may be missing depending on the binding, `GetIsTrackEnabled` can return False for enabled
tracks, so don't rely on it. Exports (`Timeline.Export`) only act on the timeline you pass, but
some calls need it to be the CURRENT timeline: `project.SetCurrentTimeline(t)` first, restore after.

## 2. Frames and offsets

- Record frames are absolute (01:00:00:00 at 25 fps = 90000).
- `item.GetLeftOffset()` = source frame where the item starts (0 = first frame of the media).
- **Mixed frame rates:** `item.GetLeftOffset()` is in TIMELINE frames, `startFrame`/`endFrame` of
  AppendToTimeline are in SOURCE frames. For a 50p clip in a 25p timeline that is a factor 2 (clip comes
  out half as long AND from the wrong place). Use `item.GetSourceStartFrame()` + (delta · clipFPS/timelineFPS).
- `mediaPool.AppendToTimeline([{mediaPoolItem, startFrame, endFrame, recordFrame, trackIndex, mediaType}])`:
  `endFrame` is **exclusive** (start 1000, end 1100 → 100 frames). `mediaType` 1 = video only,
  2 = audio only. Places exactly at `recordFrame` without rippling.
- `timeline.DeleteClips(items, False)` = lift (no ripple). Deleting video items does NOT
  remove linked audio items (verified).
- Source timecodes of camera files are unreliable for sync (free-run drift, recorders on
  29.97 DF vs 25 fps timelines). Sync by position in a hand-synced timeline, not by TC.

## 3. Multicam

- **Create:** `mediaPool.CreateMulticamClip(clips, opts)` exists (sync by TC/audio/in/out/marker),
  but it cannot reproduce a hand-made sync and can't put two files of one camera on one angle
  at arbitrary positions.
- **What works: FCPXML import.** Write an FCPXML with `<media><multicam>` and one `<mc-angle>`
  per camera (`<gap>` + `<asset-clip offset=...>` at the exact sync positions, several clips per
  angle are fine), plus a tiny project with one `<mc-clip>`. Import with
  `mediaPool.ImportTimelineFromFile(path, {"importSourceClips": True})` → a real Multicam
  media pool item + its own copies of the source clips (move them into a "Source Clips"
  subfolder) + a throwaway timeline (delete it).
  **NOT `importSourceClips: False`:** the multicam then looks fine via API/DRT (correct paths)
  but every angle clip is MEDIA OFFLINE in the UI. Always check one screenshot
  (`resolve_screenshot`) after creating media: red clips = offline.
  Take asset attributes (`start`, `duration`, `src`, `audioChannels`) from a Resolve FCPXML
  export of the sync timeline (`resolve.EXPORT_FCPXML_1_10`; it writes a `.fcpxml` bundle
  directory, read `Info.fcpxml`). Audio-only angles (field recorder) work too.
- Multicam frame 0 = `tcStart` of the FCPXML multicam (use 01:00:00:00 = the sync timeline's
  start), so: multicam source frame = sync-timeline record frame − 90000.
  Resolve shows the multicam Start TC as 02:00:00:00 internally; ignore that.
- **Verify a multicam:** FCPXML export does NOT write multicams back (only a gap).
  Export the timeline as **DRT** (`resolve.EXPORT_DRT`, a ZIP): `SeqContainer/*.xml` holds the
  angle clips with `<Start>` (internal, offset +90000) and `<Duration>`.
- **Active angle cannot be set via API** (no SetAngle). Appended multicam items use angle 1 for
  video AND audio. So if the edit should play a separate recorder (e.g. lav on a Zoom), bake that
  audio into EVERY camera angle instead of a separate audio angle:
  - camera assets with `hasAudio="0"` (`srcEnable="video"` on the asset-clip is ignored by
    Resolve, the camera sound would land as a 2nd audio track in the angle),
  - recorder clip as connected clip (`lane="-1"`) on the angle's first gap, channel picked with
    `<audio-channel-source srcCh="3" role="dialogue"/>` (honored → 1-ch multicam audio),
  - Resolve reads the connected clip's `offset` as the angle's INTERNAL absolute time, whose
    base is 02:00:00:00 (180000 @25): offset = 180000 + (syncPos − 90000) frames. With the
    "correct" FCPXML value (relative to gap start) the clip lands ~1 h too early and the
    multicam gets way too long. Check `Frames` of the multicam + DRT.
  - Append without `mediaType` → linked video (V1) + audio (A1) multicam items.
- ImportTimelineFromFile fails silently (returns None) if a timeline with the FCPXML project's
  name already exists. Delete old test timelines first.
  `FlattenMulticam` and `PerformMulticamSmartSwitch` exist.
- **Replacing stacked angle edits with multicam items:** for each item,
  sync position = (item's clip start in the sync timeline) + leftOffset; group items of all
  tracks by record range (merge overlaps, they happen when a camera file changes mid-segment;
  assert all pieces give the same offset), lift the old video items, append the multicam
  video-only on V1 with `startFrame = syncPos − 90000`. Leave the audio tracks untouched.

- **Auto-sync without a hand-synced timeline (livestream: many cams + program recording):**
  extract audio with ffmpeg (`-vn -af "pan=mono|c0=c0+c1,aresample=4000" -f f32le`, a few
  seconds per file even for huge BRAW/ProRes, use `-ss/-t` windows for cameras), then
  correlate against the program recording. Plain waveform xcorr fails (room mic vs program mix);
  what works: band-pass 200-1800 Hz → log RMS envelope at 100 Hz → positive diff (onsets) →
  normalized FFT xcorr (peak/2nd-peak > 3 = solid). Pre-show windows (quiet) give junk, use
  windows from the actual show. Check drift with a second, late window.
  Silent sources (e.g. vMix ISO recordings): correlate frame-difference energy of 32x18 gray
  frames (`scale=32:18,format=gray -r 60000/1001 -f rawvideo`) against the camera they show.
  Camera TCs ("time of day") were NOT reliable (one cam 0.9 s off), only within one camera.
- Mixed rates work: 59.94 assets inside a 25p UHD FCPXML multicam (asset `format` = the 59.94
  format from the Resolve export, positions/durations on the 25 grid).
- **Generic generator pattern (event with stage + interviews):** one spec per multicam (angles = list of
  video clips with sync position in seconds, audio lanes = list of clips + source channel), T0 = earliest
  video start - 2 s so angle 1 always has the leading gap the connected audio needs. Video on the 25 grid,
  connected audio sample-exact via `start` (asset start + seconds, as n/48000).
- **Resolve's FCPXML export drops clips on MONO audio tracks** (seen with single-channel recorder WAVs).
  Build those assets yourself: `start="0/1s"`, `duration="<samples>/<rate>s"`, `audioChannels="1"`, file URL.
- **Identify recorder tracks from metadata, not guesses:** Zoom F6 BWF tags (`ffprobe -show_entries format_tags`)
  list `zTRK1=TrL zTRK2=TrR zTRK4=Tr2` -> channel 3 is the isolated input, L/R are the identical mix.
  Then measure per channel (`pan=mono|c0=cN,volumedetect`, and `c0-c1` for dual mono):
  one channel live + other silent = wireless/lav receiver on a camera; L-R silent = dual mono.
- Stage events: the house desk recording (e.g. Yamaha CL "SONGxxx.MP3", ID3 title = start time) is the
  best sync reference and main audio; organiser program feeds (50p 1080) sync against it as an extra angle.
- **Many short handheld clips (5-30 s, camera mic) during a talk:** single global xcorr peaks are weak
  (peak/2nd-peak 1.5-3), but the clips that do hit give the camera clock offset (file creation time vs
  reference, constant to about 1 s). Then accept a clip only if a peak (global or in a +-6 s window) lies
  within 1.5 s of the clock prediction, refine +-0.5 s on a 2 ms envelope; the rest goes on a separate
  "CA" angle at the clock position (+-1 s). Adding angles later: keep T0/length from the main cams so the
  multicam time (and transcripts) stays the same.
- **Never delete/replace a multicam that may be in use** (check `GetClipProperty('Usage')` and scan timelines).
  Deleting it leaves the user's edit with dead items (`GetMediaPoolItem()` None).
- **Repairing such an edit / building an edit WITH angles:** the active angle IS settable via FCPXML import:
  `<mc-clip ref="mc1" offset=REC start=(180000+In)/25s duration=..><mc-source angleID="ang2" srcEnable="video"/></mc-clip>`,
  audio as connected `<mc-clip lane="-1" ...><mc-source angleID="ang1" srcEnable="audio"/>` (its offset is in the
  parent's local time, i.e. also 180000-based). `start` must use the 02:00:00:00 internal base, otherwise
  `GetLeftOffset()` comes out as In-90000. The import brings a new copy of the multicam (+ its source clips,
  sometimes TWICE: delete the set with Usage 0). Old angle per item: DRT export, `FieldsBlob` (hex, zstd frame
  from magic 28b52ffd, or plain) contains `ang<N>` for video and `Camera <N>` for audio. Clip volume:
  `GetProperty('AudioVolume')` / `SetProperty('AudioVolume', dB)` works on audio items.
- **AppendToTimeline + multichannel clips:** a 16-ch clip mapped as 16 mono tracks spreads over
  ALL audio tracks from `trackIndex` on, and later appends onto those tracks silently do
  nothing while still returning True. Always re-read the tracks after appending.

## 3b. Fairlight / mixer

- The API cannot read or set buses, bus routing, track FX or plugins (only track names/subtypes,
  enable/lock, clip volume). DRT and FCPXML exports do NOT contain mixer data either.
- What exists: `resolve.GetFairlightPresets()` + `project.ApplyFairlightPresetToCurrentTimeline(name)`.
  So a mixer template (buses, routing, FX with settings) has to be saved once as a Fairlight preset
  in the UI and then applied by script.
- Track FX in the mixer (Voice Iso, Dial Lev): a click TOGGLES them on/off, it does not open them.
  Settings are in the Inspector (Audio tab) with the track selected. Plugin slots under "Effects"
  open their window with a single click.
- Multicam audio order: each connected clip becomes its own angle ("Camera N"); attach all audio
  sources to angle 1's first gap with lane -1/-2/-3 in the wanted order, video assets hasAudio=0.
- Reading the mixer = screenshot of the Fairlight page with the mixer panel dragged wide.
  Careful with clicks there: a click near the transport opened cinema/fullscreen playback and
  started playback. Stop with space/escape and check the timecode stands still.

## 4. Subtitles and text

- Subtitle API is read-only (SetName fails). Round-trip via SRT with timeline-start-relative TCs.
- Transcripts come from the subtitle track of the current timeline, never transcribe yourself.
- NXT Captions maps words to subtitle clips: the word count of the .txt must never change.

## 5. Fusion / templates

- Never set comp values blindly, let Fusion write the format. Read generator comps by
  appending them as a real clip and using `GetFusionCompCount` + `GetFusionCompByIndex`.
- `.setting` → media pool item: `InsertFusionComposition` + `ImportFusionComp` + `CreateFusionClip`
  (`ImportMedia` does not work).
- `.drb` = ZIP + doubly zlib-compressed comps, never recompress comps when merging.
- Character Level Styling via the StyledTextCLS modifier; Fusion takes LineSpacing from the line,
  not the master; stale render after a CLS paste → toggle PassThrough.

## 6. Render queue

- One render job per marker: read markers → `SetRenderSettings` (MarkIn/MarkOut) → `AddRenderJob`.
  Beware the AddRenderJob freeze (see MCP notes). Only with the user's go.

- `timeline.AddMarker` colors: Blue, Cyan, Green, Yellow, Red, Pink, Purple, Fuchsia, Rose, Lavender, Sky, Mint, Lemon, Sand, Cocoa, Cream. **"Orange" is invalid** and AddMarker silently returns False; always check the return value.

## 7. FCPXML import: several multicams in one file

- **angleIDs must be unique across the whole file.** Two multicams that both use "ang1"/"ang2"
  crash Resolve on import (signal 11, seen on 21.1 and 21.2.1). Prefix them per multicam
  (`mc1ang1`, `mc2ang1`, ...) in `mc-angle` AND every `mc-source`; prefix asset ids too, keep one `format`.
  With unique ids, 2+ multicams import fine into one timeline.
- Stacking angles works: spine `mc-clip` ang1 video + connected `mc-clip lane="1"` ang2 video (V2)
  + `lane="-1"` ang1 audio, child offset/start on the 180000 base. Gaps between interviews: `<gap>` in the spine.
- With offline media, `importSourceClips: True` returns None; `False` imports (clips offline).
