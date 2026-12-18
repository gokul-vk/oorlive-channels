#!/usr/bin/env python3
"""
OorLive Strict Live Stream Validator (HLS + MPEG-DASH + Direct TS).
- Strips tracking '?origin=github.com/...' while preserving stream tokens
- Rejects ended VOD playlists (#EXT-X-ENDLIST) and frozen/stale playlists via 2-pass sequence check
- Downloads up to 384 KB per segment and enforces minimum transfer speed & latency limits
- Uses ffprobe to verify playable Android video codecs (H.264/HEVC/VP8/VP9/AV1) & real resolution
- Rejects DRM-protected/static MPEG-DASH (.mpd) streams and invalid SSL certificates (configurable)
- Supports exclude.txt, force_keep.txt, duplicate merging into backupUrls, and detailed status stats
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RAW_PATH = ROOT / os.getenv("RAW_CHANNELS_PATH", "sources/channels_raw.json")
EXCLUDE_PATH = ROOT / os.getenv("EXCLUDE_PATH", "exclude.txt")
FORCE_KEEP_PATH = ROOT / os.getenv("FORCE_KEEP_PATH", "force_keep.txt")
OUT_CHANNELS = ROOT / os.getenv("OUT_CHANNELS_PATH", "channels.json")
OUT_DEAD = ROOT / os.getenv("OUT_DEAD_PATH", "dead_channels.json")
OUT_STATUS = ROOT / os.getenv("OUT_STATUS_PATH", "status.json")

TIMEOUT = float(os.getenv("CHECK_TIMEOUT", "8"))
WORKERS = int(os.getenv("CHECK_WORKERS", "32"))
MIN_GOOD = int(os.getenv("MIN_GOOD_CHANNELS", "10"))
ALLOW_INSECURE_SSL = os.getenv("ALLOW_INSECURE_SSL", "false").lower() in ("1", "true", "yes")
STRICT_LIVE_CHECK = os.getenv("STRICT_LIVE_CHECK", "true").lower() in ("1", "true", "yes")
USE_FFPROBE = os.getenv("USE_FFPROBE", "true").lower() in ("1", "true", "yes")

SAMPLE_BYTES = int(os.getenv("SAMPLE_BYTES", "393216"))  # 384 KB sample for speed + ffprobe
MIN_SEGMENT_BYTES = 8192                                 # Reject tiny/corrupt < 8 KB segments
MIN_SPEED_KBPS = float(os.getenv("MIN_SPEED_KBPS", "80"))  # Minimum 80 KB/s (~640 kbps)
MAX_SEGMENT_TIME = float(os.getenv("MAX_SEGMENT_TIME", "7.5"))

FFPROBE_BIN = shutil.which("ffprobe")
SUPPORTED_VIDEO_CODECS = {"h264", "hevc", "h265", "vp8", "vp9", "av1", "mpeg4"}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13; TV) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "*/*",
}

SSL_STRICT = ssl.create_default_context()
SSL_RELAXED = ssl.create_default_context()
SSL_RELAXED.check_hostname = False
SSL_RELAXED.verify_mode = ssl.CERT_NONE
try:
    SSL_RELAXED.set_ciphers("DEFAULT:@SECLEVEL=1")
except ssl.SSLError:
    pass


def clean_url(url: str) -> str:
    """Remove tracking '?origin=github.com/...' while preserving stream tokens."""
    if not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        if not parsed.query:
            return raw
        params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered = [
            (k, v)
            for k, v in params
            if not (k.lower() == "origin" and "github.com" in v.lower())
        ]
        if len(filtered) == len(params):
            return raw
        new_query = urllib.parse.urlencode(filtered, doseq=True)
        return urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment)
        )
    except ValueError:
        return raw


def safe_url(url: str) -> bool:
    """Allow only public HTTP/HTTPS URLs; block localhost and private LAN IPs."""
    if not isinstance(url, str):
        return False
    url = url.strip()
    if not url or len(url) > 4096:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        if parsed.username or parsed.password:
            return False
        host = parsed.hostname.lower().rstrip(".")
        if host == "localhost" or host.endswith((".local", ".internal")):
            return False
        try:
            if not ipaddress.ip_address(host).is_global:
                return False
        except ValueError:
            pass
        return True
    except ValueError:
        return False


def fetch_bytes(
    url: str,
    max_bytes: int = 131072,
    retries: int = 1,
    no_cache: bool = False,
) -> tuple[bytes, str, float, float]:
    """
    Fetch bytes safely with timing metrics.
    Returns: (data, final_url, total_elapsed_sec, body_read_sec)
    """
    if not safe_url(url):
        raise ValueError("Unsafe URL")

    req_headers = dict(HEADERS)
    if no_cache:
        req_headers["Cache-Control"] = "no-cache"
        req_headers["Pragma"] = "no-cache"

    def _open(ctx):
        t0 = time.monotonic()
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as resp:
            final_url = resp.geturl()
            if not safe_url(final_url):
                raise ValueError("Unsafe redirect target")
            if resp.status not in (200, 206):
                raise ValueError(f"HTTP {resp.status}")
            t_headers = time.monotonic()
            data = resp.read(max_bytes)
            t_end = time.monotonic()
            return data, final_url, (t_end - t0), max(t_end - t_headers, 0.01)

    last_err = None
    for attempt in range(retries + 1):
        try:
            return _open(SSL_STRICT)
        except urllib.error.HTTPError as err:
            last_err = err
            if err.code in (500, 502, 503, 504) and attempt < retries:
                continue
            raise
        except urllib.error.URLError as err:
            last_err = err
            if isinstance(err.reason, ssl.SSLError):
                if ALLOW_INSECURE_SSL:
                    try:
                        return _open(SSL_RELAXED)
                    except Exception as ssl_err:
                        last_err = ssl_err
                        if attempt < retries and isinstance(ssl_err, (TimeoutError, socket.timeout)):
                            continue
                        raise ssl_err
                raise ssl.SSLError(f"SSL certificate error: {err.reason}")
            if isinstance(err.reason, (TimeoutError, socket.timeout)) and attempt < retries:
                continue
            raise
        except (TimeoutError, socket.timeout) as err:
            last_err = err
            if attempt < retries:
                continue
            raise
    raise last_err


def valid_mpeg_ts(data: bytes) -> bool:
    """Verify 3 consecutive 188-byte MPEG-TS sync bytes (0x47 / 71)."""
    if len(data) < 564:
        return False
    limit = min(188, len(data) - 376)
    return any(
        data[o] == 0x47 and data[o + 188] == 0x47 and data[o + 376] == 0x47
        for o in range(limit)
    )


def valid_fmp4(data: bytes) -> bool:
    """Verify fMP4/CMAF box headers for Media3 ExoPlayer HLS streams."""
    head = data[:64]
    return any(sig in head for sig in (b"ftyp", b"moof", b"styp", b"sidx"))


def resolution_label(height: int, fallback_name: str = "") -> str:
    if height >= 2160:
        return "4K"
    if height >= 1080:
        return "FHD"
    if height >= 720:
        return "HD"
    if height > 0:
        return "SD"
    m = re.search(r"\b(4K|1080p|FHD|720p|HD|576p|480p|360p|SD)\b", fallback_name, re.I)
    if m:
        val = m.group(1).upper()
        if val == "1080P":
            return "FHD"
        if val == "720P":
            return "HD"
        if val in ("576P", "480P", "360P"):
            return "SD"
        return val
    return "LIVE"


def check_segment_speed(seg_bytes: bytes, total_sec: float, read_sec: float) -> tuple[bool, str]:
    """Ensure the stream delivers enough data fast enough to avoid buffering loops in Android."""
    size = len(seg_bytes)
    if size < MIN_SEGMENT_BYTES:
        return False, f"Tiny/corrupt segment ({size} bytes)"
    if total_sec > MAX_SEGMENT_TIME:
        return False, f"Slow server (response {total_sec:.1f}s > {MAX_SEGMENT_TIME:.1f}s)"

    size_kb = size / 1024.0
    if size >= 131072:  # >= 128 KB: measure full effective throughput
        speed_kbps = size_kb / max(total_sec, 0.05)
    else:               # Smaller complete segment: measure body transfer throughput
        speed_kbps = size_kb / max(read_sec, 0.05)

    if speed_kbps < MIN_SPEED_KBPS:
        return False, f"Slow server ({speed_kbps:.0f} KB/s < {MIN_SPEED_KBPS:.0f} KB/s)"
    return True, f"{speed_kbps:.0f} KB/s"


def evaluate_ffprobe_streams(streams: list[dict], allow_zero_dim: bool = False) -> tuple[bool, int, str]:
    """Validate that ffprobe detected a playable Android video stream."""
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    if not video_streams:
        return False, 0, "No video track (ffprobe)"

    max_height = 0
    best_codec = ""
    unsupported_codecs = []

    for vs in video_streams:
        codec = str(vs.get("codec_name") or "").lower().strip()
        width = int(vs.get("width") or 0)
        height = int(vs.get("height") or 0)
        if codec not in SUPPORTED_VIDEO_CODECS:
            if codec:
                unsupported_codecs.append(codec)
            continue
        if width > 0 and height > 0:
            if height > max_height:
                max_height = height
                best_codec = codec
        elif allow_zero_dim and not best_codec:
            best_codec = codec

    if best_codec:
        return True, max_height, f"OK ({best_codec})"
    if unsupported_codecs:
        return False, 0, f"Unsupported codec ({','.join(sorted(set(unsupported_codecs)))})"
    return False, 0, "Unreadable video frame (ffprobe 0x0)"


def probe_bytes_with_ffprobe(media_bytes: bytes, allow_zero_dim: bool = False) -> tuple[bool, int, str]:
    """Run ffprobe locally on downloaded media bytes via stdin (fast, zero extra network I/O)."""
    if not USE_FFPROBE or not FFPROBE_BIN:
        return True, 0, "OK (no ffprobe)"

    cmd = [
        FFPROBE_BIN,
        "-hide_banner",
        "-v", "error",
        "-analyzeduration", "3000000",
        "-probesize", "1000000",
        "-show_entries", "stream=codec_type,codec_name,width,height",
        "-of", "json",
        "-i", "pipe:0",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=media_bytes,
            capture_output=True,
            timeout=6,
            check=False,
        )
        if not proc.stdout:
            return False, 0, "Corrupt media packet (ffprobe)"
        info = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return evaluate_ffprobe_streams(info.get("streams") or [], allow_zero_dim=allow_zero_dim)
    except subprocess.TimeoutExpired:
        return False, 0, "ffprobe timeout"
    except Exception as e:
        return False, 0, f"ffprobe error: {str(e)[:40]}"


def probe_url_with_ffprobe(url: str) -> tuple[bool, int, str]:
    """Run ffprobe directly on an MPEG-DASH (.mpd) URL to verify real segment playback."""
    if not USE_FFPROBE or not FFPROBE_BIN:
        return True, 0, "OK (MPD without ffprobe)"

    cmd = [
        FFPROBE_BIN,
        "-hide_banner",
        "-v", "error",
        "-user_agent", HEADERS["User-Agent"],
        "-rw_timeout", str(int(TIMEOUT * 1_000_000)),
        "-analyzeduration", "4000000",
        "-probesize", "1000000",
        "-show_entries", "stream=codec_type,codec_name,width,height",
        "-of", "json",
        "-i", url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=max(10, int(TIMEOUT) + 4),
            check=False,
        )
        if not proc.stdout:
            err_tail = (proc.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
            short_err = err_tail[-1][:60] if err_tail else "MPD segments unreadable"
            return False, 0, f"MPD probe failed: {short_err}"
        info = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return evaluate_ffprobe_streams(info.get("streams") or [], allow_zero_dim=False)
    except subprocess.TimeoutExpired:
        return False, 0, "MPD ffprobe timeout"
    except Exception as e:
        return False, 0, f"MPD probe error: {str(e)[:40]}"


def parse_master_variants(manifest: str, base_url: str) -> tuple[list[str], int]:
    """Return top 3 variant URLs (preferring <=1080p H.264/AVC) and max height."""
    lines = [ln.strip() for ln in manifest.splitlines() if ln.strip()]
    variants = []
    max_height = 0

    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        if i + 1 >= len(lines) or lines[i + 1].startswith("#"):
            continue

        res_m = re.search(r"RESOLUTION=\d+x(\d+)", line, re.I)
        height = int(res_m.group(1)) if res_m else 0
        if height > max_height:
            max_height = height

        bw_m = re.search(r"BANDWIDTH=(\d+)", line, re.I)
        bw = int(bw_m.group(1)) if bw_m else 0

        codec_m = re.search(r'CODECS="([^"]+)"', line, re.I)
        codecs = codec_m.group(1).lower() if codec_m else ""
        is_hevc_only = any(c in codecs for c in ("hvc1", "hev1", "av01")) and "avc1" not in codecs

        variant_url = urllib.parse.urljoin(base_url, lines[i + 1])
        if not safe_url(variant_url):
            continue

        variants.append((int(is_hevc_only), int(height > 1080), abs((height or 720) - 720), bw, variant_url))

    variants.sort()
    return [v[-1] for v in variants[:3]], max_height


def parse_media_playlist(manifest: str, base_url: str) -> dict:
    """Parse HLS media playlist for live sequence, target duration, DRM keys, fMP4 init, and segments."""
    info = {
        "valid": False,
        "reason": "Invalid media playlist",
        "ended": False,
        "encrypted": False,
        "is_fmp4": False,
        "init_url": "",
        "target_duration": 6,
        "media_sequence": -1,
        "segments": [],
        "last_segment": "",
    }

    if "#EXT-X-ENDLIST" in manifest:
        info["ended"] = True
        info["reason"] = "VOD/Ended (#EXT-X-ENDLIST)"
        return info

    if "#EXT-X-TARGETDURATION:" not in manifest or "#EXTINF:" not in manifest:
        info["reason"] = "Empty or malformed playlist"
        return info

    td_m = re.search(r"#EXT-X-TARGETDURATION:(\d+)", manifest)
    if td_m:
        info["target_duration"] = max(2, int(td_m.group(1)))

    seq_m = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", manifest)
    if seq_m:
        info["media_sequence"] = int(seq_m.group(1))

    for line in manifest.splitlines():
        s = line.strip()
        if s.startswith("#EXT-X-KEY:") and not re.search(r"METHOD=NONE\b", s, re.I):
            info["encrypted"] = True
            info["reason"] = "Encrypted/DRM HLS stream"
            return info
        if s.startswith("#EXT-X-MAP:"):
            info["is_fmp4"] = True
            uri_m = re.search(r'URI="([^"]+)"', s)
            if uri_m:
                init_u = urllib.parse.urljoin(base_url, uri_m.group(1))
                if safe_url(init_u):
                    info["init_url"] = init_u

    lines = [ln.strip() for ln in manifest.splitlines() if ln.strip()]
    segments = []
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF:") and i + 1 < len(lines):
            nxt = lines[i + 1]
            if not nxt.startswith("#"):
                seg_url = urllib.parse.urljoin(base_url, nxt)
                if safe_url(seg_url):
                    segments.append(seg_url)

    if not segments:
        info["reason"] = "No segment URLs in playlist"
        return info

    info["valid"] = True
    info["segments"] = segments[-2:]  # Test near-tail live segments
    info["last_segment"] = segments[-1]
    return info


def inspect_stream(url: str, channel_name: str = "") -> tuple[bool, str, str]:
    """
    Strictly verify that a stream is actively live, fast enough, unencrypted, and playable on Android.
    Returns: (is_live, quality_label, reason)
    """
    try:
        raw, final_url, total_sec, read_sec = fetch_bytes(url, max_bytes=SAMPLE_BYTES, retries=1, no_cache=True)
    except urllib.error.HTTPError as e:
        return False, "LIVE", f"HTTP {e.code}"
    except ssl.SSLError as e:
        return False, "LIVE", str(e)[:80]
    except Exception as e:
        return False, "LIVE", str(e)[:80]

    text = raw.decode("utf-8-sig", errors="replace").lstrip()

    # Case 1: MPEG-DASH (.mpd)
    if re.search(r"<MPD\b", text[:2048], re.I):
        if re.search(r"<ContentProtection\b|widevine|playready", text, re.I):
            return False, "LIVE", "DRM protected MPD"
        if re.search(r'\btype=["\']static["\']', text[:2048], re.I):
            return False, "LIVE", "Static VOD MPD"
        if not re.search(r"<(Period|AdaptationSet|Representation)\b", text, re.I):
            return False, "LIVE", "Invalid MPD manifest"

        ok_probe, probed_h, probe_reason = probe_url_with_ffprobe(final_url)
        if not ok_probe:
            return False, "LIVE", probe_reason
        heights = [int(h) for h in re.findall(r'\bheight=["\'](\d+)["\']', text, re.I)]
        best_h = probed_h or (max(heights) if heights else 0)
        return True, resolution_label(best_h, channel_name), f"OK (MPEG-DASH / {probe_reason})"

    # Case 2: Direct raw MPEG-TS stream (non-HLS)
    if not text.startswith("#EXTM3U"):
        if not valid_mpeg_ts(raw):
            return False, "LIVE", "Not #EXTM3U, MPD or MPEG-TS"
        ok_spd, spd_msg = check_segment_speed(raw, total_sec, read_sec)
        if not ok_spd:
            return False, "LIVE", spd_msg
        ok_probe, probed_h, probe_reason = probe_bytes_with_ffprobe(raw, allow_zero_dim=True)
        if not ok_probe:
            return False, "LIVE", probe_reason
        return True, resolution_label(probed_h, channel_name), f"OK (Direct TS, {spd_msg})"

    # Case 3: HLS Master or Media Playlist
    max_height = 0
    if "#EXT-X-STREAM-INF:" in text:
        variant_urls, max_height = parse_master_variants(text, final_url)
        if not variant_urls:
            return False, "LIVE", "No playable HLS variants"
    else:
        variant_urls = [final_url]

    last_reason = "No valid segments"
    for v_url in variant_urls:
        try:
            t_poll1 = time.monotonic()
            if v_url == final_url:
                media_text, media_base = text, final_url
            else:
                v_raw, media_base, _, _ = fetch_bytes(v_url, max_bytes=131072, retries=1, no_cache=True)
                media_text = v_raw.decode("utf-8-sig", errors="replace").lstrip()

            pl1 = parse_media_playlist(media_text, media_base)
            if not pl1["valid"]:
                last_reason = pl1["reason"]
                continue

            # Fetch optional fMP4 init segment once
            init_bytes = b""
            if pl1["is_fmp4"] and pl1["init_url"]:
                try:
                    init_bytes, _, _, _ = fetch_bytes(pl1["init_url"], max_bytes=65536, retries=0)
                except Exception:
                    init_bytes = b""

            seg_ok = False
            probed_height = 0
            spd_info = ""

            for seg in pl1["segments"]:
                try:
                    seg_bytes, _, seg_total, seg_read = fetch_bytes(seg, max_bytes=SAMPLE_BYTES, retries=0)
                    if pl1["is_fmp4"]:
                        if not (valid_fmp4(seg_bytes) or valid_fmp4(init_bytes)):
                            last_reason = "Invalid fMP4 segment bytes"
                            continue
                    elif not valid_mpeg_ts(seg_bytes):
                        last_reason = "Invalid MPEG-TS bytes"
                        continue

                    ok_spd, spd_msg = check_segment_speed(seg_bytes, seg_total, seg_read)
                    if not ok_spd:
                        last_reason = spd_msg
                        continue

                    probe_payload = (init_bytes + seg_bytes) if pl1["is_fmp4"] else seg_bytes
                    ok_probe, p_height, probe_reason = probe_bytes_with_ffprobe(probe_payload)
                    if not ok_probe:
                        last_reason = probe_reason
                        continue

                    seg_ok = True
                    probed_height = p_height
                    spd_info = spd_msg
                    break
                except urllib.error.HTTPError as e:
                    last_reason = f"Segment HTTP {e.code}"
                except ssl.SSLError as e:
                    last_reason = str(e)[:80]
                except Exception as e:
                    last_reason = f"Segment error: {str(e)[:50]}"

            if not seg_ok:
                continue

            # Pass 2: Strict Live Sequence Verification (catches frozen/stale playlists)
            if STRICT_LIVE_CHECK:
                wait_sec = max(5.0, min(float(pl1["target_duration"]) + 2.0, 12.0))
                remaining = wait_sec - (time.monotonic() - t_poll1)
                if remaining > 0:
                    time.sleep(remaining)

                try:
                    v_raw2, media_base2, _, _ = fetch_bytes(media_base, max_bytes=131072, retries=0, no_cache=True)
                    media_text2 = v_raw2.decode("utf-8-sig", errors="replace").lstrip()
                    pl2 = parse_media_playlist(media_text2, media_base2)
                    if not pl2["valid"]:
                        last_reason = pl2["reason"]
                        continue

                    seq_advanced = (
                        pl1["media_sequence"] >= 0
                        and pl2["media_sequence"] > pl1["media_sequence"]
                    )
                    seg_changed = pl2["last_segment"] != pl1["last_segment"]
                    if not seq_advanced and not seg_changed:
                        last_reason = f"Frozen/Stale playlist (unchanged after {wait_sec:.0f}s)"
                        continue
                except Exception as e:
                    last_reason = f"Recheck error: {str(e)[:50]}"
                    continue

            final_height = probed_height or max_height
            quality = resolution_label(final_height, channel_name)
            return True, quality, f"OK (LIVE, {spd_info})"

        except urllib.error.HTTPError as e:
            last_reason = f"Variant HTTP {e.code}"
        except ssl.SSLError as e:
            last_reason = str(e)[:80]
        except Exception as e:
            last_reason = f"Variant error: {str(e)[:50]}"

    return False, resolution_label(max_height, channel_name), last_reason


def load_rules(path: Path, allow_domain: bool = False) -> set[str]:
    rules = set()
    if not path.exists():
        return rules
    valid_prefixes = ("id:", "name:", "url:", "domain:") if allow_domain else ("id:", "name:", "url:")
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        low = line.casefold()
        if not low.startswith(valid_prefixes):
            raise ValueError(f"Invalid rule in {path.name}: {line}")
        rules.add(low)
        if low.startswith("url:"):
            cleaned = clean_url(line[4:])
            if cleaned:
                rules.add(f"url:{cleaned}".casefold())
    return rules


def stable_channel_id(name: str, region: str) -> str:
    """Deterministic 31-bit positive ID so favorites survive playlist reordering."""
    seed = f"{name.strip().casefold()}|{region.strip().casefold()}".encode("utf-8")
    num = int.from_bytes(hashlib.sha256(seed).digest()[:4], "big") & 0x7FFFFFFF
    return str(num or 1)


def get_channel_name(item: dict) -> str:
    """Extract channel display name across OorLive and standard schemas."""
    for k in ("name_eng", "name", "title", "tvg_name_ta", "channel_name"):
        val = str(item.get(k) or "").strip()
        if val:
            return val
    return ""


def detect_url_key(item: dict) -> str:
    for k in ("url", "streamUrl", "stream_url", "link"):
        if k in item and isinstance(item[k], str):
            return k
    return "url"


def normalize_and_merge(raw_list: list[dict], exclusions: set[str]) -> list[dict]:
    """Strip tracking origin params, filter excluded items, and merge duplicates into backupUrls."""
    merged = {}
    order_keys = []

    for item in raw_list:
        if not isinstance(item, dict):
            continue
        name = get_channel_name(item)
        name_ta = str(item.get("tvg_name_ta") or "").strip()
        region = str(item.get("region") or item.get("district") or item.get("group_title") or "Unknown").strip()
        state = str(item.get("state") or "Tamil Nadu").strip()
        url_key = detect_url_key(item)
        primary_url = str(item.get(url_key) or "").strip()
        existing_backups = item.get("backupUrls") or item.get("backup_urls") or []
        if isinstance(existing_backups, str):
            existing_backups = [existing_backups]

        cid = str(item.get("id") or "").strip()
        if (
            (cid and f"id:{cid}".casefold() in exclusions)
            or (name and f"name:{name}".casefold() in exclusions)
            or (name_ta and f"name:{name_ta}".casefold() in exclusions)
        ):
            continue

        candidate_urls = []
        for raw_u in [primary_url] + list(existing_backups):
            u = clean_url(str(raw_u or ""))
            if u and safe_url(u) and f"url:{u}".casefold() not in exclusions:
                if u not in candidate_urls:
                    candidate_urls.append(u)

        if not name or not candidate_urls:
            continue

        group_key = (name.casefold(), region.casefold(), state.casefold())
        if group_key not in merged:
            entry = dict(item)
            entry["_url_key"] = url_key
            entry["_candidates"] = candidate_urls
            if not cid:
                entry["id"] = stable_channel_id(name, region)
            merged[group_key] = entry
            order_keys.append(group_key)
        else:
            existing_list = merged[group_key]["_candidates"]
            for u in candidate_urls:
                if u not in existing_list:
                    existing_list.append(u)
            if not merged[group_key].get("logo") and item.get("logo"):
                merged[group_key]["logo"] = item["logo"]
            if not merged[group_key].get("tvg_name_ta") and name_ta:
                merged[group_key]["tvg_name_ta"] = name_ta

    return [merged[k] for k in order_keys]


def is_force_kept(entry: dict, rules: set[str]) -> bool:
    """Return True if channel matches force_keep.txt (e.g., India-only geo-blocked stream)."""
    if not rules:
        return False
    cid = str(entry.get("id") or "").strip()
    name = get_channel_name(entry)
    name_ta = str(entry.get("tvg_name_ta") or "").strip()
    if cid and f"id:{cid}".casefold() in rules:
        return True
    if name and f"name:{name}".casefold() in rules:
        return True
    if name_ta and f"name:{name_ta}".casefold() in rules:
        return True
    for u in entry.get("_candidates", []):
        if f"url:{u}".casefold() in rules:
            return True
        host = (urllib.parse.urlsplit(u).hostname or "").lower().rstrip(".")
        if host:
            for r in rules:
                if r.startswith("domain:"):
                    dom = r[7:].strip().lstrip(".")
                    if dom and host.endswith(dom):
                        return True
    return False


def bucket_reason(reason: str) -> str:
    """Group error text into readable summary categories for status.json."""
    low = reason.lower()
    if "frozen/stale" in low:
        return "Frozen/Stale playlist"
    if "slow server" in low:
        return "Slow server"
    if "vod/ended" in low or "static vod" in low:
        return "VOD/Ended stream"
    if "drm" in low or "encrypted" in low:
        return "DRM/Encrypted"
    if "ffprobe" in low or "codec" in low or "video track" in low:
        return "Invalid video/codec (ffprobe)"
    if "ssl" in low or "tls" in low or "certificate" in low:
        return "SSL error"
    if "timed out" in low or "timeout" in low:
        return "Timeout"
    if "http 404" in low:
        return "HTTP 404"
    if "http 403" in low:
        return "HTTP 403"
    if "http 400" in low:
        return "HTTP 400"
    if "http 5" in low:
        return "HTTP 5xx"
    if "name or service" in low or "connection refused" in low or "unreachable" in low:
        return "DNS/Connection refused"
    return "Other"


def check_channel_entry(entry: dict) -> dict:
    """Test primary + backup URLs for one channel and promote working backup if needed."""
    name = get_channel_name(entry)
    candidates = entry["_candidates"]
    working = []
    errors = []
    detected_quality = "LIVE"

    for idx, url in enumerate(candidates):
        ok, quality, reason = inspect_stream(url, name)
        if ok:
            working.append((idx, url, quality))
            if detected_quality == "LIVE" and quality != "LIVE":
                detected_quality = quality
        else:
            errors.append({"url": url, "reason": reason})

    return {
        "entry": entry,
        "working": working,
        "errors": errors,
        "quality": detected_quality,
    }


def main():
    if not RAW_PATH.exists():
        raise FileNotFoundError(f"Source file not found: {RAW_PATH}")

    raw_data = json.loads(RAW_PATH.read_text(encoding="utf-8"))
    wrapper_key = None
    if isinstance(raw_data, dict):
        for k in ("channels", "data", "items"):
            if isinstance(raw_data.get(k), list):
                wrapper_key = k
                raw_list = raw_data[k]
                break
        else:
            raise ValueError("JSON object must contain a 'channels' list")
    elif isinstance(raw_data, list):
        raw_list = raw_data
    else:
        raise ValueError("Unsupported JSON format")

    exclusions = load_rules(EXCLUDE_PATH, allow_domain=False)
    force_keep_rules = load_rules(FORCE_KEEP_PATH, allow_domain=True)
    candidates = normalize_and_merge(raw_list, exclusions)

    print(
        f"Strict checking {len(candidates)} channels | workers={WORKERS} | timeout={TIMEOUT}s | "
        f"min_speed={MIN_SPEED_KBPS}KB/s | live_recheck={STRICT_LIVE_CHECK} | "
        f"ffprobe={bool(USE_FFPROBE and FFPROBE_BIN)} | insecure_ssl={ALLOW_INSECURE_SSL}",
        flush=True,
    )

    results = [None] * len(candidates)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        future_map = {pool.submit(check_channel_entry, ch): idx for idx, ch in enumerate(candidates)}
        for fut in as_completed(future_map):
            idx = future_map[fut]
            try:
                results[idx] = fut.result()
            except Exception as e:
                results[idx] = {
                    "entry": candidates[idx],
                    "working": [],
                    "errors": [{"url": "", "reason": str(e)}],
                    "quality": "LIVE",
                }

    live_channels = []
    dead_channels = []
    reason_counts = Counter()
    promoted_backups = 0
    total_backup_links = 0
    force_kept_count = 0

    for res in results:
        entry = dict(res["entry"])
        url_key = entry.pop("_url_key")
        candidates_list = entry.pop("_candidates", [])

        working = res["working"]
        if working:
            if working[0][0] > 0:
                promoted_backups += 1
            primary_url = working[0][1]
            backup_urls = [u for _, u, _ in working[1:]]
            total_backup_links += len(backup_urls)

            entry[url_key] = primary_url
            entry["backupUrls"] = backup_urls
            entry["quality"] = res["quality"]
            entry["status"] = "active"
            entry["active"] = True
            live_channels.append(entry)
        elif is_force_kept(res["entry"], force_keep_rules) and candidates_list:
            force_kept_count += 1
            entry[url_key] = candidates_list[0]
            entry["backupUrls"] = candidates_list[1:]
            entry["quality"] = resolution_label(0, get_channel_name(entry))
            entry["status"] = "active"
            entry["active"] = True
            live_channels.append(entry)
        else:
            first_reason = res["errors"][0]["reason"] if res["errors"] else "Unknown"
            reason_counts[bucket_reason(first_reason)] += 1
            dead_channels.append({
                "id": entry.get("id", ""),
                "name_eng": entry.get("name_eng") or get_channel_name(entry),
                "tvg_name_ta": entry.get("tvg_name_ta", ""),
                "group_title": entry.get("group_title", ""),
                "region": entry.get("region", ""),
                "errors": res["errors"],
            })

    print(
        f"Done: {len(live_channels)} LIVE ({force_kept_count} force-kept), "
        f"{len(dead_channels)} DEAD, {promoted_backups} backups promoted.",
        flush=True,
    )

    if len(live_channels) < MIN_GOOD:
        raise RuntimeError(
            f"Only {len(live_channels)} channels passed (< {MIN_GOOD}). "
            "Preserving existing channels.json to avoid outage."
        )

    if wrapper_key:
        out_payload = dict(raw_data)
        out_payload[wrapper_key] = live_channels
    else:
        out_payload = live_channels

    OUT_CHANNELS.write_text(
        json.dumps(out_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    OUT_DEAD.write_text(
        json.dumps(dead_channels, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    status = {
        "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "total_checked": len(candidates),
        "live_channels": len(live_channels),
        "force_kept_channels": force_kept_count,
        "dead_channels": len(dead_channels),
        "promoted_backups": promoted_backups,
        "working_backup_links": total_backup_links,
        "ffprobe_enabled": bool(USE_FFPROBE and FFPROBE_BIN),
        "strict_live_check": STRICT_LIVE_CHECK,
        "allow_insecure_ssl": ALLOW_INSECURE_SSL,
        "rejection_summary": dict(reason_counts.most_common()),
    }
    OUT_STATUS.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
