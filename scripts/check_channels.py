import concurrent.futures
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# =========================================================
# ஃபைல் பாதைகள் (நீங்கள் தரும் லிங்குக்கு ஏற்ப இங்கே பெயரை மாற்றலாம்)
# =========================================================
INPUT_RAW_FILE = Path("sources/channels_raw.json")
DUPLICATES_FILE = Path("sources/duplicates.json")

OUTPUT_LIVE_JSON = Path("channels.json")
OUTPUT_SLOW_JSON = Path("channels_slow_network.json")
OUTPUT_SPEED_JSON = Path("channels_speed_network.json")
OUTPUT_DEAD_JSON = Path("dead_channels.json")
OUTPUT_STATUS_JSON = Path("status.json")
OLD_EXTRA_DIR = Path("live_by_language")

# =========================================================
# டீப் செக் & நெட்வொர்க் அமைப்புகள்
# =========================================================
MAX_WORKERS = 30
TIMEOUT_FIRST = 9
TIMEOUT_RETRY = 12
FFPROBE_TIMEOUT = 8
MIN_PASS_THRESHOLD = 10  # நெட்வொர்க் பிழையால் 0 சேனல்கள் வந்தால் பழைய channels.json அழியாது

SLOW_MAX_BITRATE_KBPS = 1200     # <= 1200 kbps (அல்லது ABR குறைந்த தரம்) => Slow Network
SLOW_ABR_MIN_BITRATE_KBPS = 900  # ABR-ல் 900 kbps-க்குக் கீழ் ஆப்ஷன் இருந்தால் => Slow Network
SLOW_MAX_LATENCY_MS = 3000       # 3 விநாடிக்குள் பதில் வர வேண்டும்

LANGUAGE_SORT_ORDER = {
    "tamil": 1,
    "telugu": 2,
    "malayalam": 3,
    "kannada": 4,
    "hindi": 5,
    "english": 6,
}

UA_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
UA_PLAYER = "ExoPlayerLib/2.19.1 (Linux; Android 14) OorLiveTV/1.0"
UA_VLC = "VLC/3.0.20 LibVLC/3.0.20"

SSL_CTX = ssl._create_unverified_context()
HAS_FFPROBE = shutil.which("ffprobe") is not None
IST = timezone(timedelta(hours=5, minutes=30))


def build_headers(user_agent: str, url: str, with_referer: bool = False) -> dict:
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Connection": "close",
    }
    if with_referer:
        parsed = urllib.parse.urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        headers["Referer"] = origin + "/"
        headers["Origin"] = origin
    return headers


def fetch_bytes(
    url: str,
    user_agent: str,
    max_bytes: int = 32768,
    timeout: int = TIMEOUT_FIRST,
    with_referer: bool = False,
) -> tuple[int, str, bytes, str, float, float]:
    """URL-ஐப் பதிவிறக்கி (status, content_type, data, final_url, latency_ms, speed_kbps) தரும்."""
    req = urllib.request.Request(url, headers=build_headers(user_agent, url, with_referer))
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        t_headers = time.perf_counter()
        status = getattr(resp, "status", 200)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        data = resp.read(max_bytes)
        t_done = time.perf_counter()

    latency_ms = round((t_headers - t0) * 1000, 1)
    read_secs = max(t_done - t_headers, 0.005)
    speed_kbps = round((len(data) * 8 / 1000.0) / read_secs, 1)  # kilobits/sec
    return status, ctype, data, final_url, latency_ms, speed_kbps


def parse_m3u8_variants(text: str, base_url: str) -> list[dict]:
    """Master M3U8-ல் உள்ள அனைத்து Bitrate & Resolution ஆப்ஷன்களையும் பிரிக்கும்."""
    variants = []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            bw_match = re.search(r"(?:AVERAGE-)?BANDWIDTH=(\d+)", line, re.IGNORECASE)
            res_match = re.search(r"RESOLUTION=(\d+)x(\d+)", line, re.IGNORECASE)
            bw_kbps = round(int(bw_match.group(1)) / 1000) if bw_match else 0
            width = int(res_match.group(1)) if res_match else 0
            height = int(res_match.group(2)) if res_match else 0

            uri = ""
            for j in range(idx + 1, len(lines)):
                if not lines[j].startswith("#"):
                    uri = urllib.parse.urljoin(base_url, lines[j])
                    break
                if lines[j].startswith("#EXT-X-STREAM-INF"):
                    break
            if uri:
                variants.append({
                    "uri": uri,
                    "bitrate_kbps": bw_kbps,
                    "width": width,
                    "height": height,
                })
    variants.sort(key=lambda v: (v["bitrate_kbps"] or 999999, v["height"] or 9999))
    return variants


def extract_media_segments(text: str, base_url: str) -> list[str]:
    segs = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            segs.append(urllib.parse.urljoin(base_url, line))
    return segs


def probe_with_ffprobe(url: str, user_agent: str = UA_PLAYER, timeout: int = FFPROBE_TIMEOUT) -> dict:
    """ffprobe மூலம் துல்லியமான resolution, bitrate, video/audio codec கண்டறியும்."""
    if not HAS_FFPROBE:
        return {"ok": False}

    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        "-analyzeduration", "3000000",
        "-probesize", "2000000",
    ]
    if url.startswith(("http://", "https://")):
        cmd += ["-user_agent", user_agent, "-rw_timeout", str(timeout * 1_000_000)]
    cmd.append(url)

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 2)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"ok": False, "latency_ms": elapsed_ms}

        info = json.loads(proc.stdout)
        streams = info.get("streams", [])
        fmt = info.get("format", {})

        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not video and not audio:
            return {"ok": False, "latency_ms": elapsed_ms}

        width = int(video.get("width") or 0) if video else 0
        height = int(video.get("height") or 0) if video else 0
        v_codec = (video.get("codec_name") or "") if video else ""
        a_codec = (audio.get("codec_name") or "") if audio else ""

        raw_br = (
            (video.get("bit_rate") if video else None)
            or fmt.get("bit_rate")
            or (audio.get("bit_rate") if audio else None)
            or 0
        )
        bitrate_kbps = round(int(raw_br) / 1000) if str(raw_br).isdigit() else 0

        return {
            "ok": True,
            "width": width,
            "height": height,
            "bitrate_kbps": bitrate_kbps,
            "video_codec": v_codec,
            "audio_codec": a_codec,
            "latency_ms": elapsed_ms,
        }
    except Exception:
        return {"ok": False}


def http_attempt(url: str, user_agent: str, timeout: int, with_referer: bool) -> dict:
    """ஒரு முழு HTTP/HLS/MPD ஸ்ட்ரீம் முயற்சி."""
    try:
        status, ctype, data, final_url, latency_ms, speed_kbps = fetch_bytes(
            url, user_agent=user_agent, max_bytes=49152, timeout=timeout, with_referer=with_referer
        )
        if status >= 400 or not data:
            return {"ok": False, "reason": f"http_{status}", "retryable": status not in (404, 410)}

        head_lower = data[:400].decode("utf-8", errors="ignore").lower().lstrip()
        if head_lower.startswith(("<!doctype html", "<html", "<?xml version=\"1.0\"?>\n<error")):
            return {"ok": False, "reason": "html_error_page", "retryable": False}

        # 1. HLS (.m3u8)
        if "#extm3u" in head_lower or ".m3u8" in final_url.lower():
            text = data.decode("utf-8", errors="ignore")
            if "#EXTM3U" not in text:
                return {"ok": False, "reason": "invalid_m3u8", "retryable": True}

            has_abr = False
            min_bitrate_kbps = 0
            max_bitrate_kbps = 0
            min_height = 0
            max_height = 0
            max_width = 0
            media_text = text
            media_url = final_url

            if "#EXT-X-STREAM-INF" in text:
                variants = parse_m3u8_variants(text, final_url)
                if not variants:
                    return {"ok": False, "reason": "empty_master_playlist", "retryable": False}

                has_abr = len(variants) > 1
                bitrates = [v["bitrate_kbps"] for v in variants if v["bitrate_kbps"] > 0]
                heights = [v["height"] for v in variants if v["height"] > 0]
                widths = [v["width"] for v in variants if v["width"] > 0]
                min_bitrate_kbps = min(bitrates) if bitrates else 0
                max_bitrate_kbps = max(bitrates) if bitrates else 0
                min_height = min(heights) if heights else 0
                max_height = max(heights) if heights else 0
                max_width = max(widths) if widths else 0

                # முதலில் மிகக் குறைந்த variant-ஐ எடுத்துச் சோதிக்கும் (வேகமான சரிபார்ப்பு)
                chosen = variants[0]["uri"]
                v_status, _, v_data, v_final, v_lat, _ = fetch_bytes(
                    chosen, user_agent=user_agent, max_bytes=49152, timeout=timeout, with_referer=with_referer
                )
                if v_status >= 400 or not v_data:
                    return {"ok": False, "reason": f"variant_http_{v_status}", "retryable": True}
                media_text = v_data.decode("utf-8", errors="ignore")
                media_url = v_final
                latency_ms = max(latency_ms, v_lat)

            segments = extract_media_segments(media_text, media_url)
            if not segments:
                return {"ok": False, "reason": "no_media_segments", "retryable": True}

            # கடைசி லைவ் செக்மென்ட்டை பதிவிறக்கி உண்மையான வேகம் & டேட்டாவைச் சரிபார்க்கும்
            seg_url = segments[-1]
            s_status, _, s_data, _, s_lat, s_speed = fetch_bytes(
                seg_url, user_agent=user_agent, max_bytes=65536, timeout=timeout, with_referer=with_referer
            )
            if s_status >= 400 or len(s_data) < 188:
                return {"ok": False, "reason": "dead_media_segment", "retryable": True}

            # செக்மென்ட் #EXT-X-TARGETDURATION வைத்து தோராய bitrate கணக்கிடுதல் (ffprobe இல்லையென்றாலும்)
            return {
                "ok": True,
                "protocol": "hls",
                "has_abr": has_abr,
                "min_bitrate_kbps": min_bitrate_kbps,
                "max_bitrate_kbps": max_bitrate_kbps,
                "min_height": min_height,
                "max_height": max_height,
                "max_width": max_width,
                "latency_ms": round((latency_ms + s_lat) / 2, 1),
                "download_kbps": s_speed,
                "probe_url": seg_url if not has_abr else final_url,
                "user_agent": user_agent,
            }

        # 2. MPEG-DASH (.mpd)
        if "<mpd" in head_lower or ".mpd" in final_url.lower():
            if "<mpd" not in head_lower:
                return {"ok": False, "reason": "invalid_mpd", "retryable": True}
            text = data.decode("utf-8", errors="ignore")
            bws = [round(int(x) / 1000) for x in re.findall(r'bandwidth="(\d+)"', text, re.IGNORECASE)]
            hs = [int(x) for x in re.findall(r'height="(\d+)"', text, re.IGNORECASE)]
            ws = [int(x) for x in re.findall(r'width="(\d+)"', text, re.IGNORECASE)]
            return {
                "ok": True,
                "protocol": "dash",
                "has_abr": len(set(bws)) > 1,
                "min_bitrate_kbps": min(bws) if bws else 0,
                "max_bitrate_kbps": max(bws) if bws else 0,
                "min_height": min(hs) if hs else 0,
                "max_height": max(hs) if hs else 0,
                "max_width": max(ws) if ws else 0,
                "latency_ms": latency_ms,
                "download_kbps": speed_kbps,
                "probe_url": "",
                "user_agent": user_agent,
            }

        # 3. நேரடி TS / MP4 / ஆடியோ-வீடியோ ஸ்ட்ரீம்
        if any(t in ctype for t in ("video/", "audio/", "application/octet-stream", "mpegurl", "mp2t")):
            if len(data) >= 512:
                return {
                    "ok": True,
                    "protocol": "direct",
                    "has_abr": False,
                    "min_bitrate_kbps": 0,
                    "max_bitrate_kbps": 0,
                    "min_height": 0,
                    "max_height": 0,
                    "max_width": 0,
                    "latency_ms": latency_ms,
                    "download_kbps": speed_kbps,
                    "probe_url": final_url,
                    "user_agent": user_agent,
                }

        return {"ok": False, "reason": "non_media_content", "retryable": True}

    except urllib.error.HTTPError as e:
        return {"ok": False, "reason": f"http_{e.code}", "retryable": e.code not in (404, 410)}
    except urllib.error.URLError as e:
        err_str = str(e.reason).lower()
        if isinstance(e.reason, socket.gaierror) or "name or service not known" in err_str or "nodename" in err_str:
            return {"ok": False, "reason": "dns_not_found", "retryable": False}
        if "timed out" in err_str:
            return {"ok": False, "reason": "timeout", "retryable": True}
        return {"ok": False, "reason": "connection_error", "retryable": True}
    except TimeoutError:
        return {"ok": False, "reason": "timeout", "retryable": True}
    except Exception as e:
        return {"ok": False, "reason": type(e).__name__, "retryable": True}


def classify_quality_and_network(info: dict) -> tuple[str, str, str]:
    """(quality, resolution_str, network_type) ஆகியவற்றைத் துல்லியமாகத் தீர்மானிக்கும்."""
    max_h = info.get("max_height", 0)
    min_h = info.get("min_height", 0) or max_h
    max_w = info.get("max_width", 0)
    min_br = info.get("min_bitrate_kbps", 0)
    max_br = info.get("max_bitrate_kbps", 0) or min_br
    has_abr = info.get("has_abr", False)
    latency_ms = info.get("latency_ms", 0)

    # 1. வீடியோ தரம் (Quality Label)
    if max_h >= 1080:
        quality = "FHD"
    elif max_h >= 720:
        quality = "HD"
    elif max_h > 0:
        quality = "SD"
    elif max_br >= 1800:
        quality = "HD"
    elif max_br > 0:
        quality = "SD"
    else:
        quality = "LIVE"

    resolution_str = f"{max_w}x{max_h}" if (max_w and max_h) else (f"{max_h}p" if max_h else "Unknown")

    # 2. Slow Network vs Speed Network பிரிப்பு
    if has_abr and (
        (0 < min_br <= SLOW_ABR_MIN_BITRATE_KBPS)
        or (0 < min_h <= 480)
    ):
        network_type = "slow_network"
    elif 0 < max_br <= SLOW_MAX_BITRATE_KBPS and latency_ms <= SLOW_MAX_LATENCY_MS:
        network_type = "slow_network"
    elif max_br == 0 and 0 < max_h <= 576 and latency_ms <= SLOW_MAX_LATENCY_MS:
        network_type = "slow_network"
    elif max_br == 0 and max_h == 0:
        # Bitrate/Resolution கிடைக்காதபோது சர்வர் வேகத்தைப் பார்த்துப் பிரிக்கும்
        network_type = "slow_network" if latency_ms <= 1500 else "speed_network"
    else:
        network_type = "speed_network"

    return quality, resolution_str, network_type


def deep_check_channel(ch: dict) -> dict:
    """ஒரு சேனலை முழுமையாக ஆய்வு செய்து Live / Dead + டீப் மெட்ரிக்ஸ் தரும்."""
    url = (ch.get("url") or "").strip()
    if not url:
        return {"channel": ch, "is_live": False, "reason": "empty_url"}

    # RTMP / RTSP போன்ற HTTP அல்லாத லிங்குகளை நேரடியாக ffprobe மூலம் சோதிக்கும்
    if not url.startswith(("http://", "https://")):
        if url.startswith(("rtmp://", "rtsp://", "mms://")):
            fp = probe_with_ffprobe(url, UA_VLC, timeout=FFPROBE_TIMEOUT)
            if fp.get("ok"):
                info = {
                    "protocol": url.split("://")[0].lower(),
                    "has_abr": False,
                    "min_bitrate_kbps": fp.get("bitrate_kbps", 0),
                    "max_bitrate_kbps": fp.get("bitrate_kbps", 0),
                    "min_height": fp.get("height", 0),
                    "max_height": fp.get("height", 0),
                    "max_width": fp.get("width", 0),
                    "latency_ms": fp.get("latency_ms", 0),
                    "download_kbps": fp.get("bitrate_kbps", 0),
                    "video_codec": fp.get("video_codec", ""),
                    "audio_codec": fp.get("audio_codec", ""),
                }
                quality, res_str, net_type = classify_quality_and_network(info)
                return {
                    "channel": ch,
                    "is_live": True,
                    "quality": quality,
                    "resolution": res_str,
                    "network_type": net_type,
                    "metrics": info,
                }
            return {"channel": ch, "is_live": False, "reason": "rtmp_dead"}
        return {"channel": ch, "is_live": False, "reason": "unsupported_protocol"}

    # முயற்சி 1: Chrome User-Agent
    res = http_attempt(url, user_agent=UA_CHROME, timeout=TIMEOUT_FIRST, with_referer=False)

    # முயற்சி 2 (Retry): தோல்வியடைந்தால் ExoPlayer UA + Referer கொண்டு மீண்டும் சோதிக்கும்
    if not res.get("ok") and res.get("retryable", True):
        res = http_attempt(url, user_agent=UA_PLAYER, timeout=TIMEOUT_RETRY, with_referer=True)

    # முயற்சி 3 (ffprobe Fallback): HTTP சோதனை சந்தேகமாகத் தோற்றால், ஓடும் சேனல் விடுபடாமல் இருக்க ffprobe செக்
    if not res.get("ok") and res.get("reason") not in ("dns_not_found", "http_404", "http_410", "html_error_page"):
        fp = probe_with_ffprobe(url, UA_PLAYER, timeout=FFPROBE_TIMEOUT)
        if fp.get("ok"):
            res = {
                "ok": True,
                "protocol": "ffprobe_verified",
                "has_abr": False,
                "min_bitrate_kbps": fp.get("bitrate_kbps", 0),
                "max_bitrate_kbps": fp.get("bitrate_kbps", 0),
                "min_height": fp.get("height", 0),
                "max_height": fp.get("height", 0),
                "max_width": fp.get("width", 0),
                "latency_ms": fp.get("latency_ms", 0),
                "download_kbps": fp.get("bitrate_kbps", 0),
                "video_codec": fp.get("video_codec", ""),
                "audio_codec": fp.get("audio_codec", ""),
                "probe_url": "",
            }

    if not res.get("ok"):
        return {"channel": ch, "is_live": False, "reason": res.get("reason", "dead")}

    # ஓடும் சேனலில் Resolution அல்லது Bitrate தெரியவில்லை என்றால் ffprobe மூலம் துல்லியமாகப் பெறும்
    if HAS_FFPROBE and (res.get("max_height", 0) == 0 or res.get("max_bitrate_kbps", 0) == 0) and res.get("probe_url"):
        fp = probe_with_ffprobe(res["probe_url"], res.get("user_agent", UA_CHROME), timeout=6)
        if fp.get("ok"):
            if fp.get("height", 0) > 0:
                res["max_height"] = max(res.get("max_height", 0), fp["height"])
                res["min_height"] = res["min_height"] or fp["height"]
            if fp.get("width", 0) > 0:
                res["max_width"] = max(res.get("max_width", 0), fp["width"])
            if fp.get("bitrate_kbps", 0) > 0:
                res["max_bitrate_kbps"] = max(res.get("max_bitrate_kbps", 0), fp["bitrate_kbps"])
                res["min_bitrate_kbps"] = res["min_bitrate_kbps"] or fp["bitrate_kbps"]
            res["video_codec"] = fp.get("video_codec", "")
            res["audio_codec"] = fp.get("audio_codec", "")

    quality, res_str, net_type = classify_quality_and_network(res)
    return {
        "channel": ch,
        "is_live": True,
        "quality": quality,
        "resolution": res_str,
        "network_type": net_type,
        "metrics": res,
    }


def sort_key(ch: dict) -> tuple:
    lang = (ch.get("language") or "").strip().lower()
    region = (ch.get("region") or "").strip().lower()
    is_general = 1 if region in {"", "general", "பொது", "unknown"} else 0
    district_key = region.split(";")[-1].strip() if ";" in region else region
    name_key = (ch.get("name_eng") or ch.get("tvg_name_ta") or "").strip().lower()
    return (
        LANGUAGE_SORT_ORDER.get(lang, 99),
        is_general,
        district_key,
        region,
        name_key,
    )


def renumber_list(items: list[dict]) -> list[dict]:
    items.sort(key=sort_key)
    numbered = []
    for idx, item in enumerate(items, start=1):
        copy_item = dict(item)
        copy_item["id"] = str(idx)
        numbered.append(copy_item)
    return numbered


def fresh_write_json(path: Path, payload) -> None:
    """பழைய ஃபைலை டெலீட் செய்துவிட்டுப் புதிய ஃபைலாகச் சேமிக்கும்."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_github_summary(status_payload: dict) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = [
        "## OorLive Deep Analysis & 3-Hour Live Report",
        "",
        f"- **கடைசி அப்டேட் (IST):** `{status_payload['updated_at_ist']}`",
        f"- **மொத்த சேனல்கள் (Checked):** `{status_payload['checked_total']}`",
        f"- **ஓடும் சேனல்கள் (Live):** `{status_payload['live']}`",
        f"- **ஸ்லோ நெட்வொர்க் (Slow Network):** `{status_payload['slow_network_live']}` (`{OUTPUT_SLOW_JSON}`)",
        f"- **ஸ்பீட் நெட்வொர்க் (Speed Network):** `{status_payload['speed_network_live']}` (`{OUTPUT_SPEED_JSON}`)",
        f"- **ஓடாத சேனல்கள் (Dead):** `{status_payload['dead']}` (`{OUTPUT_DEAD_JSON}`)",
        f"- **டூப்ளிகேட் பிரிக்கப்பட்டவை:** `{status_payload['duplicates_separated']}`",
        f"- **`ffprobe` டீப் ஆய்வு:** `{'Enabled' if HAS_FFPROBE else 'Disabled'}` | **நேரம்:** `{status_payload['duration_seconds']}s`",
        "",
        "### மொழி வாரியான முழு அட்டவணை",
        "",
        "| வரிசை | மொழி | மொத்தம் | Live | Slow Net | Speed Net | Dead | `channels.json` நம்பர் |",
        "| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]

    by_lang = status_payload["by_language"]
    ranges = status_payload["channel_id_ranges"]
    ordered_langs = sorted(
        by_lang.keys(),
        key=lambda l: (LANGUAGE_SORT_ORDER.get(l.lower(), 99), l.lower()),
    )
    for pos, lang in enumerate(ordered_langs, start=1):
        st = by_lang[lang]
        lines.append(
            f"| {pos} | **{lang}** | {st['total']} | {st['live']} | "
            f"{st['slow_network']} | {st['speed_network']} | {st['dead']} | `{ranges.get(lang, '-')}` |"
        )
    lines.append("")

    report_text = "\n".join(lines)
    print("\n" + report_text)
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(report_text + "\n")


def main():
    start_time = time.time()

    if not INPUT_RAW_FILE.exists():
        raise FileNotFoundError(f"Missing input file: {INPUT_RAW_FILE}")

    channels = json.loads(INPUT_RAW_FILE.read_text(encoding="utf-8"))
    total = len(channels)
    if total == 0:
        raise RuntimeError("sources/channels_raw.json is empty!")

    dup_count = 0
    if DUPLICATES_FILE.exists():
        try:
            dup_count = len(json.loads(DUPLICATES_FILE.read_text(encoding="utf-8")))
        except Exception:
            dup_count = 0

    print(
        f"Starting Deep Analysis for {total} channels "
        f"(workers={MAX_WORKERS}, ffprobe={HAS_FFPROBE})..."
    )

    results = [None] * total
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {executor.submit(deep_check_channel, ch): idx for idx, ch in enumerate(channels)}
        for future in concurrent.futures.as_completed(future_map):
            idx = future_map[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                results[idx] = {"channel": channels[idx], "is_live": False, "reason": str(e)}

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %I:%M:%S %p IST")

    live_all = []
    slow_list = []
    speed_list = []
    dead_list = []
    dead_reasons: dict[str, int] = {}
    lang_stats: dict[str, dict] = {}

    for r in results:
        ch = r["channel"]
        lang = (ch.get("language") or "English").strip()
        region = (ch.get("region") or "General").strip()
        is_general = region.lower() in {"", "general", "பொது", "unknown"}

        st = lang_stats.setdefault(lang, {
            "total": 0, "live": 0, "dead": 0,
            "slow_network": 0, "speed_network": 0,
            "with_district": 0, "general": 0,
        })
        st["total"] += 1

        if r.get("is_live"):
            m = r.get("metrics", {})
            net_type = r["network_type"]
            st["live"] += 1
            st[net_type] += 1
            if is_general:
                st["general"] += 1
            else:
                st["with_district"] += 1

            entry = {
                "id": "",
                "state": ch.get("state", "Tamil Nadu"),
                "language": lang,
                "tvg_name_ta": ch.get("tvg_name_ta") or ch.get("name_eng", ""),
                "name_eng": ch.get("name_eng") or ch.get("tvg_name_ta", ""),
                "group_title": ch.get("group_title", "PLC"),
                "region": region or "General",
                "logo": ch.get("logo", ""),
                "url": ch["url"],
                "status": "active",
                "active": True,
                "backupUrls": ch.get("backupUrls", []),
                "quality": r["quality"],
                "resolution": r["resolution"],
                "network_type": net_type,
                "bitrate_kbps": m.get("max_bitrate_kbps", 0),
                "min_bitrate_kbps": m.get("min_bitrate_kbps", 0),
                "has_abr": m.get("has_abr", False),
                "response_ms": m.get("latency_ms", 0),
                "download_kbps": m.get("download_kbps", 0),
                "protocol": m.get("protocol", "hls"),
            }
            live_all.append(entry)
            if net_type == "slow_network":
                slow_list.append(entry)
            else:
                speed_list.append(entry)
        else:
            reason = r.get("reason", "dead")
            st["dead"] += 1
            dead_reasons[reason] = dead_reasons.get(reason, 0) + 1
            dead_list.append({
                "id": "",
                "state": ch.get("state", "Tamil Nadu"),
                "language": lang,
                "tvg_name_ta": ch.get("tvg_name_ta") or ch.get("name_eng", ""),
                "name_eng": ch.get("name_eng") or ch.get("tvg_name_ta", ""),
                "group_title": ch.get("group_title", "PLC"),
                "region": region or "General",
                "logo": ch.get("logo", ""),
                "url": ch["url"],
                "status": "dead",
                "active": False,
                "dead_reason": reason,
                "checked_at_ist": now_ist,
            })

    # மொழி வரிசை & 1..N தொடர் நம்பர்கள்
    live_all = renumber_list(live_all)
    slow_list = renumber_list(slow_list)
    speed_list = renumber_list(speed_list)
    dead_list = renumber_list(dead_list)

    # channels.json-க்குள் ஒவ்வொரு மொழியின் நம்பர் வரம்பு
    lang_first_last: dict[str, list[int]] = {}
    for idx, item in enumerate(live_all, start=1):
        lg = item["language"]
        if lg not in lang_first_last:
            lang_first_last[lg] = [idx, idx]
        else:
            lang_first_last[lg][1] = idx
    lang_ranges = {lg: f"#{rng[0]} - #{rng[1]}" for lg, rng in lang_first_last.items()}

    live_count = len(live_all)
    dead_count = len(dead_list)
    elapsed = round(time.time() - start_time, 1)

    # பழைய ஃபைல்களை டெலீட் செய்துவிட்டுப் புதிய ஃபைல்களாகச் சேமித்தல்
    updated_live = False
    if live_count >= MIN_PASS_THRESHOLD:
        fresh_write_json(OUTPUT_LIVE_JSON, live_all)
        fresh_write_json(OUTPUT_SLOW_JSON, slow_list)
        fresh_write_json(OUTPUT_SPEED_JSON, speed_list)
        fresh_write_json(OUTPUT_DEAD_JSON, dead_list)
        if OLD_EXTRA_DIR.exists() and OLD_EXTRA_DIR.is_dir():
            shutil.rmtree(OLD_EXTRA_DIR)
        updated_live = True

    status_payload = {
        "updated_at_ist": now_ist,
        "updated_at_utc": now_utc,
        "schedule": "Every 3 hours",
        "ffprobe_enabled": HAS_FFPROBE,
        "checked_total": total,
        "live": live_count,
        "slow_network_live": len(slow_list),
        "speed_network_live": len(speed_list),
        "dead": dead_count,
        "duplicates_separated": dup_count,
        "duration_seconds": elapsed,
        "files_updated": updated_live,
        "files": {
            "live_all": str(OUTPUT_LIVE_JSON),
            "slow_network": str(OUTPUT_SLOW_JSON),
            "speed_network": str(OUTPUT_SPEED_JSON),
            "dead_channels": str(OUTPUT_DEAD_JSON),
            "status": str(OUTPUT_STATUS_JSON),
        },
        "channel_id_ranges": lang_ranges,
        "by_language": lang_stats,
        "dead_reasons": dict(sorted(dead_reasons.items(), key=lambda x: x[1], reverse=True)),
    }
    fresh_write_json(OUTPUT_STATUS_JSON, status_payload)
    write_github_summary(status_payload)

    if not updated_live:
        raise RuntimeError(
            f"Only {live_count} channels passed (< {MIN_PASS_THRESHOLD} minimum). Kept old channels.json."
        )


if __name__ == "__main__":
    main()
