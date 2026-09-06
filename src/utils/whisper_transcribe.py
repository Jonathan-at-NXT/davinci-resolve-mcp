"""
Local audio transcription using mlx-whisper (optimized for Apple M-series chips).

Ported from barckley75/resolve-claude-mcp for the compound-tool server.
Long files are split into chunks with ffmpeg so each transcription call
completes well within any MCP timeout. mlx-whisper / ffmpeg are imported
lazily so the server runs fine without them until the whisper tool is used.
"""

import logging
import os
import shutil
import subprocess
import tempfile
from typing import Optional, List, Dict, Any

logger = logging.getLogger("ResolveMCP")

# Only the -mlx (and turbo) repos are publicly downloadable; the un-suffixed
# mlx-community/whisper-large-v3 etc. return 401 (gated). Verified 2026-07-13.
WHISPER_MODELS = {
    "tiny": "mlx-community/whisper-tiny-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "large": "mlx-community/whisper-large-v3-mlx",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "turbo": "mlx-community/whisper-large-v3-turbo",
}

DEFAULT_MODEL = "turbo"
CHUNK_SECONDS = 300  # 5 minutes


def _get_model_repo(model: str) -> str:
    if "/" in model:
        return model
    repo = WHISPER_MODELS.get(model)
    if repo is None:
        raise ValueError(
            f"Unknown model '{model}'. Choose from: {', '.join(WHISPER_MODELS.keys())} "
            f"or pass a full HuggingFace repo path."
        )
    return repo


def _get_duration(path: str) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", path],
        text=True,
    ).strip()
    return float(out)


def _extract_chunk(src: str, start: float, duration: float, dst: str):
    subprocess.run(
        ["ffmpeg", "-y", "-ss", str(start), "-t", str(duration), "-i", src,
         "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", dst],
        capture_output=True, check=True,
    )


def _split_audio(path: str, chunk_sec: int, tmp_dir: str) -> List[Dict[str, Any]]:
    total = _get_duration(path)
    chunks = []
    offset = 0.0
    idx = 0
    while offset < total:
        chunk_path = os.path.join(tmp_dir, f"chunk_{idx:04d}.wav")
        _extract_chunk(path, offset, chunk_sec, chunk_path)
        chunks.append({"path": chunk_path, "offset": offset})
        offset += chunk_sec
        idx += 1
    return chunks


def transcribe(
    audio_path: str,
    model: str = DEFAULT_MODEL,
    language: Optional[str] = None,
    word_timestamps: bool = False,
    initial_prompt: Optional[str] = None,
    chunk_seconds: int = CHUNK_SECONDS,
) -> Dict[str, Any]:
    """Transcribe an audio/video file using mlx-whisper. Auto-chunks long files."""
    try:
        import mlx_whisper
    except ImportError:
        raise ImportError(
            "mlx-whisper is not installed. Install into the server venv with: "
            "~/dev/davinci-resolve-mcp/venv/bin/pip install 'mlx-whisper>=0.4.3'"
        )

    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    repo = _get_model_repo(model)
    duration = _get_duration(audio_path)
    decode_options: Dict[str, Any] = {}
    if language:
        decode_options["language"] = language

    if duration <= chunk_seconds:
        res = mlx_whisper.transcribe(
            audio_path, path_or_hf_repo=repo, word_timestamps=word_timestamps,
            initial_prompt=initial_prompt, verbose=False, **decode_options,
        )
        return {"language": res.get("language", "unknown"),
                "text": res.get("text", ""),
                "segments": [_clean_seg(s, word_timestamps) for s in res.get("segments", [])]}

    tmp_dir = tempfile.mkdtemp(prefix="resolve_whisper_")
    try:
        chunks = _split_audio(audio_path, chunk_seconds, tmp_dir)
        all_segments: List[Dict[str, Any]] = []
        all_text_parts: List[str] = []
        detected_language = None
        for i, chunk in enumerate(chunks):
            result = mlx_whisper.transcribe(
                chunk["path"], path_or_hf_repo=repo, word_timestamps=word_timestamps,
                initial_prompt=initial_prompt, verbose=False, **decode_options,
            )
            if detected_language is None:
                detected_language = result.get("language")
            offset = chunk["offset"]
            for seg in result.get("segments", []):
                cs = _clean_seg(seg, word_timestamps, offset)
                all_segments.append(cs)
            text = result.get("text", "")
            if text:
                all_text_parts.append(text.strip())
                initial_prompt = text.strip()[-200:]
        return {
            "language": detected_language or "unknown",
            "text": " ".join(all_text_parts),
            "segments": all_segments,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _clean_seg(seg: Dict[str, Any], with_words: bool, offset: float = 0.0) -> Dict[str, Any]:
    """Normalize an mlx-whisper segment; optionally keep word-level timings."""
    out = {"start": float(seg["start"]) + offset, "end": float(seg["end"]) + offset,
           "text": seg["text"]}
    if with_words and seg.get("words"):
        out["words"] = [{"word": w.get("word", ""),
                         "start": float(w.get("start", 0.0)) + offset,
                         "end": float(w.get("end", 0.0)) + offset,
                         "prob": round(float(w.get("probability", 0.0)), 3)}
                        for w in seg["words"]]
    return out


def words_to_srt(segments: List[Dict[str, Any]]) -> str:
    """One SRT cue per word (needs word_timestamps). Falls back to segments if absent."""
    words = [w for seg in segments for w in seg.get("words", [])]
    if not words:
        return segments_to_srt(segments)
    lines = []
    for i, w in enumerate(words, 1):
        start = float(w["start"])
        end = float(w["end"])
        if end <= start:            # mlx can emit zero/inverted spans on short tokens
            end = start + 0.05      # 50 ms minimum so the cue is valid
        lines.append(f"{i}\n{_seconds_to_srt_time(start)} --> "
                     f"{_seconds_to_srt_time(end)}\n{w['word'].strip()}\n")
    return "\n".join(lines)


def flag_low_confidence(segments: List[Dict[str, Any]], threshold: float = 0.5) -> List[Dict[str, Any]]:
    """Return word entries below a probability threshold — candidates for human review."""
    flagged = []
    for si, seg in enumerate(segments):
        for w in seg.get("words", []):
            if w.get("prob", 1.0) < threshold:
                flagged.append({"segment": si, "word": w.get("word"),
                                "start": w.get("start"), "prob": w.get("prob")})
    return flagged


def _seconds_to_srt_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def segments_to_srt(segments: List[Dict[str, Any]]) -> str:
    lines = []
    for i, seg in enumerate(segments, 1):
        start = _seconds_to_srt_time(seg["start"])
        end = _seconds_to_srt_time(seg["end"])
        lines.append(f"{i}\n{start} --> {end}\n{seg['text'].strip()}\n")
    return "\n".join(lines)
