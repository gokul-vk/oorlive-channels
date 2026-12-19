import concurrent.futures
import http.cookiejar
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

INPUT_RAW_FILE = Path("channels_raw.json")
FALLBACK_RAW_FILE = Path("sources/channels_raw.json")
DUPLICATES_FILE = Path("duplicates.json")
HEALTH_FILE = Path("channel_health.json")

OUTPUT_LIVE_JSON = Path("channels.json")
OUTPUT_SLOW_JSON = Path("channels_slow_network.json")
OUTPUT_SPEED_JSON = Path("channels_speed_network.json")
OUTPUT_DEAD_JSON = Path("dead_channels.json")
OUTPUT_STATUS_JSON = Path("status.json")

# Android Termux & வீட்டு Wi-Fi-க்கு ஏற்ற அமைப்பு
MAX_WORKERS = 20
PER_DOMAIN_MAX = 3
MAX_M3U8_BYTES = 524288          # 512 KB (48KB வெட்டுப் பிழையை நீக்கும்)
TIMEOUT_FIRST = 10
TIMEOUT_RETRY = 14
FFPROBE_TIMEOUT = 9
MIN_PASS_THRESHOLD = 10
MAX_TEMP_STRIKES = 3             # முன்பு ஓடிய சேனல் தொடர்ந்து 3 முறை தோற்றால் மட்டுமே நீக்கப்படும்

SLOW_MAX_BITRATE_KBPS = 1200
SLOW_ABR_MIN_BITRATE_KBPS = 900
SLOW_MAX_LATENCY_MS = 3000

LANGUAGE_SORT_ORDER = {
    "tamil": 1,
    "telugu": 2,
    "malayalam": 3,
    "kannada": 4,
    "hindi": 5,
    "english": 6,
    "international": 7,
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

_domain_locks_guard = threading.Lock()
_domain_semaphores: dict[str, threading.Semaphore] = {}


def get_domain_semaphore(url: str) -> threading.Semaphore:
    host = urllib.parse.urlparse(url).netloc.lower() or "default"
    with _domain_locks_guard:
        if host not in _domain_semaphores:
            _domain_semaphores[host] = threading.Semaphore(PER_DOMAIN_MAX)
        return _domain_semaphores[host]


def make_opener() -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=SSL_CTX),
        urllib.request.HTTPCookieProcessor(cj),
    )


def clean_stream_url(url: str) -> str:
    """URL இடைவெளி மற்றும் இரட்டை '?' பிழைகளைச் சுத்தப்படுத்தும்."""
    url = (url or "").strip().replace(" ", "%20")
    if url.count("?") > 1:
        first, rest = url.split("?", 1)
        url = first + "?" + rest.replace("?", "&")
    return url


def build_headers(user_agent: str, url: str, with_referer: bool = False, extra: dict | None = None) -> dict:
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Connection": "close",
    }
    # Origin ஹெடரைத் தவிர்த்து Referer மட்டும் தேவையானபோது அனுப்பும் (http_400 தவிர்க்க)
    if with_referer:
        parsed = urllib.parse.urlparse(url)
        headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
    if extra:
        headers.update(extra)
    return headers


def fetch_bytes(
    opener: urllib.request.OpenerDirector,
    url: str,
    user_agent: str,
    max_bytes: int = MAX_M3U8_BYTES,
    timeout: int = TIMEOUT_FIRST,
    with_referer: bool = False,
    extra_headers: dict | None = None,
) -> tuple[int, str, bytes, str, float, float]:
    safe_url = clean_stream_url(url)
    req = urllib.request.Request(safe_url, headers=build_headers(user_agent, safe_url, with_referer, extra_headers))
    t0 = time.perf_counter()
    with opener.open(req, timeout=timeout) as resp:
        t_headers = time.perf_counter()
        status = getattr(resp, "status", 200)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        data = resp.read(max_bytes)
        t_done = time.perf_counter()

    latency_ms = round((t_headers - t0) * 1000, 1)
    read_secs = max(t_done - t_headers, 0.005)
    speed_kbps = round((len(data) * 8 / 1000.0) / read_secs, 1)
    return status, ctype, data, final_url, latency_ms, speed_kbps


def parse_m3u8_variants(text: str, base_url: str) -> list[dict]:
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
                variants.append({"uri": uri, "bitrate_kbps": bw_kbps, "width": width, "height": height})
    variants.sort(key=lambda v: (v["bitrate_kbps"] or 999999, v["height"] or 9999))
    return variants


def extract_media_segments(text: str, base_url: str) -> list[str]:
    segs = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            segs.append(urllib.parse.urljoin(base_url, line))
    return segs


def probe_with_ffprobe(url: str, user_agent: str = UA_PLAYER, timeout: int = FFPROBE_TIMEOUT, extra_headers: dict | None = None) -> dict:
    if not HAS_FFPROBE:
        return {"ok": False}

    safe_url = clean_stream_url(url)
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        "-analyzeduration", "3000000",
        "-probesize", "2000000",
    ]
    if safe_url.startswith(("http://", "https://")):
        ua = (extra_headers or {}).get("User-Agent", user_agent)
        cmd += ["-user_agent", ua, "-rw_timeout", str(timeout * 1_000_000)]
        if extra_headers and extra_headers.get("Referer"):
            cmd += ["-headers", f"Referer: {extra_headers['Referer']}\r\n"]
    cmd.append(safe_url)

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
        raw_br = (video.get("bit_rate") if video else None) or fmt.get("bit_rate") or (audio.get("bit_rate") if audio else None) or 0
        bitrate_kbps = round(int(raw_br) / 1000) if str(raw_br).isdigit() else 0

        return {
            "ok": True,
            "width": width,
            "height": height,
            "bitrate_kbps": bitrate_kbps,
            "latency_ms": elapsed_ms,
        }
    except Exception:
        return {"ok": False}


def http_attempt(url: str, user_agent: str, timeout: int, with_referer: bool, extra_headers: dict | None = None) -> dict:
    opener = make_opener()
    try:
        status, ctype, data, final_url, latency_ms, speed_kbps = fetch_bytes(
            opener, url, user_agent=user_agent, max_bytes=MAX_M3U8_BYTES, timeout=timeout,
            with_referer=with_referer, extra_headers=extra_headers
        )
        if status >= 400 or not data:
            return {"ok": False, "reason": f"http_{status}", "retryable": status not in (404, 410), "permanent": status in (404, 410)}

        head_lower = data[:400].decode("utf-8", errors="ignore").lower().lstrip()
        if head_lower.startswith(("<!doctype html", "<html")):
            return {"ok": False, "reason": "html_error_page", "retryable": False, "permanent": True}

        # 1. HLS (.m3u8)
        if "#extm3u" in head_lower or ".m3u8" in final_url.lower():
            text = data.decode("utf-8", errors="ignore")
            if "#EXTM3U" not in text:
                return {"ok": False, "reason": "invalid_m3u8", "retryable": True}

            has_abr = False
            min_bitrate_kbps = max_bitrate_kbps = min_height = max_height = max_width = 0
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

                v_ok = False
                for var in variants[:2]:  # முதல் variant தோற்றால் இரண்டாவது variant-ஐச் சோதிக்கும்
                    try:
                        v_status, _, v_data, v_final, v_lat, _ = fetch_bytes(
                            opener, var["uri"], user_agent=user_agent, max_bytes=MAX_M3U8_BYTES,
                            timeout=timeout, with_referer=with_referer, extra_headers=extra_headers
                        )
                        if v_status < 400 and v_data and b"#EXTM3U" in v_data:
                            media_text = v_data.decode("utf-8", errors="ignore")
                            media_url = v_final
                            latency_ms = max(latency_ms, v_lat)
                            v_ok = True
                            break
                    except Exception:
                        continue
                if not v_ok:
                    return {"ok": False, "reason": "variant_failed", "retryable": True}

            segments = extract_media_segments(media_text, media_url)
            if not segments:
                return {"ok": False, "reason": "no_media_segments", "retryable": True}

            # கடைசி செக்மென்ட் ([-1]) தவிர்த்து [-2] மற்றும் [0] ஆகியவற்றைப் பாதுகாப்பாகச் சோதிக்கும்
            candidate_segs = []
            if len(segments) >= 2:
                candidate_segs.append(segments[-2])
            candidate_segs.append(segments[0])
            if len(segments) == 1:
                candidate_segs.append(segments[-1])

            seg_ok_url = ""
            s_lat = latency_ms
            s_speed = speed_kbps
            for seg_url in dict.fromkeys(candidate_segs):
                try:
                    s_status, _, s_data, _, lat_cur, spd_cur = fetch_bytes(
                        opener, seg_url, user_agent=user_agent, max_bytes=65536, timeout=timeout,
                        with_referer=with_referer, extra_headers=extra_headers
                    )
                    if s_status < 400 and len(s_data) >= 188:
                        seg_ok_url = seg_url
                        s_lat = lat_cur
                        s_speed = spd_cur
                        break
                except Exception:
                    continue

            if not seg_ok_url:
                # பிளேலிஸ்ட் 200 OK ஆனால் செக்மென்ட் மட்டும் தோற்றால் retryable=True என ffprobe-க்கு அனுப்பும்
                return {"ok": False, "reason": "segment_fetch_failed", "retryable": True}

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
                "probe_url": seg_ok_url if not has_abr else final_url,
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

        # 3. நேரடி ஸ்ட்ரீம்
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
        return {"ok": False, "reason": f"http_{e.code}", "retryable": e.code not in (404, 410), "permanent": e.code in (404, 410)}
    except urllib.error.URLError as e:
        err_str = str(e.reason).lower()
        if isinstance(e.reason, socket.gaierror) or "name or service not known" in err_str or "nodename" in err_str:
            return {"ok": False, "reason": "dns_not_found", "retryable": False, "permanent": True}
        if "timed out" in err_str:
            return {"ok": False, "reason": "timeout", "retryable": True}
        return {"ok": False, "reason": "connection_error", "retryable": True}
    except TimeoutError:
        return {"ok": False, "reason": "timeout", "retryable": True}
    except Exception as e:
        return {"ok": False, "reason": type(e).__name__, "retryable": True}


def classify_quality_and_network(info: dict) -> tuple[str, str, str]:
    max_h = info.get("max_height", 0)
    min_h = info.get("min_height", 0) or max_h
    max_w = info.get("max_width", 0)
    min_br = info.get("min_bitrate_kbps", 0)
    max_br = info.get("max_bitrate_kbps", 0) or min_br
    has_abr = info.get("has_abr", False)
    latency_ms = info.get("latency_ms", 0)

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

    if has_abr and ((0 < min_br <= SLOW_ABR_MIN_BITRATE_KBPS) or (0 < min_h <= 480)):
        network_type = "slow_network"
    elif 0 < max_br <= SLOW_MAX_BITRATE_KBPS and latency_ms <= SLOW_MAX_LATENCY_MS:
        network_type = "slow_network"
    elif max_br == 0 and 0 < max_h <= 576 and latency_ms <= SLOW_MAX_LATENCY_MS:
        network_type = "slow_network"
    elif max_br == 0 and max_h == 0:
        network_type = "slow_network" if latency_ms <= 1500 else "speed_network"
    else:
        network_type = "speed_network"

    return quality, resolution_str, network_type


def deep_check_channel(ch: dict) -> dict:
    url = (ch.get("url") or "").strip()
    extra_headers = ch.get("http_headers") or {}
    if not url:
        return {"channel": ch, "is_live": False, "reason": "empty_url", "permanent": True}

    sem = get_domain_semaphore(url)
    with sem:
        if not url.startswith(("http://", "https://")):
            if url.startswith(("rtmp://", "rtsp://", "mms://")):
                fp = probe_with_ffprobe(url, UA_VLC, timeout=FFPROBE_TIMEOUT, extra_headers=extra_headers)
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
                    }
                    q, res_str, net = classify_quality_and_network(info)
                    return {"channel": ch, "is_live": True, "quality": q, "resolution": res_str, "network_type": net, "metrics": info}
                return {"channel": ch, "is_live": False, "reason": "rtmp_dead", "permanent": False}
            return {"channel": ch, "is_live": False, "reason": "unsupported_protocol", "permanent": True}

        # முயற்சி 1: சுத்தமான Chrome UA (Referer/Origin இல்லாமல்)
        res = http_attempt(url, user_agent=UA_CHROME, timeout=TIMEOUT_FIRST, with_referer=False, extra_headers=extra_headers)

        # முயற்சி 2: ExoPlayer UA (Referer தேவைப்படும்போது மட்டும்)
        if not res.get("ok") and res.get("retryable", True):
            need_ref = res.get("reason") in ("http_403", "http_401")
            res = http_attempt(url, user_agent=UA_PLAYER, timeout=TIMEOUT_RETRY, with_referer=need_ref, extra_headers=extra_headers)

        # முயற்சி 3: VLC UA + Referer
        if not res.get("ok") and res.get("retryable", True):
            res = http_attempt(url, user_agent=UA_VLC, timeout=TIMEOUT_RETRY, with_referer=True, extra_headers=extra_headers)

        # முயற்சி 4: ffprobe Fallback (நிரந்தரப் பிழை அல்லாத அனைத்திற்கும்)
        if not res.get("ok") and not res.get("permanent", False):
            fp = probe_with_ffprobe(url, UA_PLAYER, timeout=FFPROBE_TIMEOUT, extra_headers=extra_headers)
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
                    "probe_url": "",
                }

        if not res.get("ok"):
            return {"channel": ch, "is_live": False, "reason": res.get("reason", "dead"), "permanent": res.get("permanent", False)}

        if HAS_FFPROBE and (res.get("max_height", 0) == 0 or res.get("max_bitrate_kbps", 0) == 0) and res.get("probe_url"):
            fp = probe_with_ffprobe(res["probe_url"], res.get("user_agent", UA_CHROME), timeout=6, extra_headers=extra_headers)
            if fp.get("ok"):
                if fp.get("height", 0) > 0:
                    res["max_height"] = max(res.get("max_height", 0), fp["height"])
                    res["min_height"] = res["min_height"] or fp["height"]
                if fp.get("width", 0) > 0:
                    res["max_width"] = max(res.get("max_width", 0), fp["width"])
                if fp.get("bitrate_kbps", 0) > 0:
                    res["max_bitrate_kbps"] = max(res.get("max_bitrate_kbps", 0), fp["bitrate_kbps"])
                    res["min_bitrate_kbps"] = res["min_bitrate_kbps"] or fp["bitrate_kbps"]

        q, res_str, net = classify_quality_and_network(res)
        return {"channel": ch, "is_live": True, "quality": q, "resolution": res_str, "network_type": net, "metrics": res}


def sort_key(ch: dict) -> tuple:
    lang = (ch.get("language") or "").strip().lower()
    region = (ch.get("region") or "").strip().lower()
    is_general = 1 if region in {"", "general", "பொது", "unknown"} else 0
    district_key = region.split(";")[-1].strip() if ";" in region else region
    name_key = (ch.get("name_eng") or ch.get("tvg_name_ta") or "").strip().lower()
    return (LANGUAGE_SORT_ORDER.get(lang, 99), is_general, district_key, region, name_key)


def renumber_list(items: list[dict]) -> list[dict]:
    items.sort(key=sort_key)
    numbered = []
    for idx, item in enumerate(items, start=1):
        copy_item = dict(item)
        copy_item["id"] = str(idx)
        numbered.append(copy_item)
    return numbered


def fresh_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    start_time = time.time()
    raw_file = INPUT_RAW_FILE if INPUT_RAW_FILE.exists() else FALLBACK_RAW_FILE
    if not raw_file.exists():
        raise FileNotFoundError(f"Missing input file: {INPUT_RAW_FILE}")

    channels = json.loads(raw_file.read_text(encoding="utf-8"))
    total = len(channels)
    if total == 0:
        raise RuntimeError("channels_raw.json is empty!")

    dup_count = 0
    dup_path = DUPLICATES_FILE if DUPLICATES_FILE.exists() else Path("sources/duplicates.json")
    if dup_path.exists():
        try:
            dup_count = len(json.loads(dup_path.read_text(encoding="utf-8")))
        except Exception:
            dup_count = 0

    # 3-Strike Health History ஏற்றுதல்
    health_map: dict[str, dict] = {}
    if HEALTH_FILE.exists():
        try:
            health_map = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        except Exception:
            health_map = {}

    # ஏற்கனவே Live ஆக இருந்த சேனல்களை நினைவில் கொள்ளுதல்
    prev_live_by_url: dict[str, dict] = {}
    if OUTPUT_LIVE_JSON.exists():
        try:
            for item in json.loads(OUTPUT_LIVE_JSON.read_text(encoding="utf-8")):
                if item.get("url"):
                    prev_live_by_url[item["url"].strip()] = item
        except Exception:
            pass

    print(f"Tamil Nadu Deep Check started: {total} channels (workers={MAX_WORKERS}, ffprobe={HAS_FFPROBE})")

    results = [None] * total
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {executor.submit(deep_check_channel, ch): idx for idx, ch in enumerate(channels)}
        for future in concurrent.futures.as_completed(future_map):
            idx = future_map[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                results[idx] = {"channel": channels[idx], "is_live": False, "reason": str(e), "permanent": False}
            completed += 1
            if completed % 100 == 0 or completed == total:
                print(f"  Checked {completed}/{total}...")

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %I:%M:%S %p IST")

    live_all, slow_list, speed_list, dead_list = [], [], [], []
    grace_kept_count = 0
    dead_reasons: dict[str, int] = {}
    lang_stats: dict[str, dict] = {}
    state_live_counts: dict[str, int] = defaultdict(int)
    new_health_map: dict[str, dict] = {}

    for r in results:
        ch = r["channel"]
        url_key = (ch.get("url") or "").strip()
        lang = (ch.get("language") or "English").strip()
        state = (ch.get("state") or "Tamil Nadu").strip()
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
            state_live_counts[state] += 1
            st["general" if is_general else "with_district"] += 1

            new_health_map[url_key] = {"fails": 0, "ever_live": True, "last_ok": now_ist}
            entry = {
                "id": "",
                "state": state,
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
            (slow_list if net_type == "slow_network" else speed_list).append(entry)
        else:
            reason = r.get("reason", "dead")
            is_permanent = r.get("permanent", False)
            prev_h = health_map.get(url_key, {})
            was_live = prev_h.get("ever_live", False) or (url_key in prev_live_by_url)
            fails = (prev_h.get("fails", 0) + 1) if not is_permanent else MAX_TEMP_STRIKES
            new_health_map[url_key] = {"fails": fails, "ever_live": was_live, "last_reason": reason}

            # 3-Strike பாதுகாப்பு: முன்பு ஓடிய சேனல் தற்காலிகப் பிழையில் 1-2 முறை தோற்றால் உடனே நீக்காது
            if was_live and not is_permanent and fails < MAX_TEMP_STRIKES:
                grace_kept_count += 1
                old = prev_live_by_url.get(url_key, {})
                net_type = old.get("network_type", "speed_network")
                st["live"] += 1
                st[net_type] += 1
                state_live_counts[state] += 1
                st["general" if is_general else "with_district"] += 1

                entry = {
                    "id": "",
                    "state": state,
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
                    "quality": old.get("quality", "LIVE"),
                    "resolution": old.get("resolution", "Unknown"),
                    "network_type": net_type,
                    "bitrate_kbps": old.get("bitrate_kbps", 0),
                    "min_bitrate_kbps": old.get("min_bitrate_kbps", 0),
                    "has_abr": old.get("has_abr", False),
                    "response_ms": old.get("response_ms", 0),
                    "download_kbps": old.get("download_kbps", 0),
                    "protocol": old.get("protocol", "hls"),
                }
                live_all.append(entry)
                (slow_list if net_type == "slow_network" else speed_list).append(entry)
            else:
                st["dead"] += 1
                dead_reasons[reason] = dead_reasons.get(reason, 0) + 1
                dead_list.append({
                    "id": "",
                    "state": state,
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
                    "consecutive_fails": fails,
                    "checked_at_ist": now_ist,
                })

    live_all = renumber_list(live_all)
    slow_list = renumber_list(slow_list)
    speed_list = renumber_list(speed_list)
    dead_list = renumber_list(dead_list)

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

    updated_live = False
    if live_count >= MIN_PASS_THRESHOLD:
        fresh_write_json(OUTPUT_LIVE_JSON, live_all)
        fresh_write_json(OUTPUT_SLOW_JSON, slow_list)
        fresh_write_json(OUTPUT_SPEED_JSON, speed_list)
        fresh_write_json(OUTPUT_DEAD_JSON, dead_list)
        fresh_write_json(HEALTH_FILE, new_health_map)
        updated_live = True

    status_payload = {
        "updated_at_ist": now_ist,
        "updated_at_utc": now_utc,
        "checked_from": "Tamil Nadu (Termux Local Network)" if "TERMUX_VERSION" in os.environ else "Cloud Runner",
        "schedule": "Every 3 hours",
        "ffprobe_enabled": HAS_FFPROBE,
        "checked_total": total,
        "live": live_count,
        "grace_kept_3strike": grace_kept_count,
        "slow_network_live": len(slow_list),
        "speed_network_live": len(speed_list),
        "dead": dead_count,
        "duplicates_separated": dup_count,
        "duration_seconds": elapsed,
        "files_updated": updated_live,
        "channel_id_ranges": lang_ranges,
        "by_language": lang_stats,
        "by_state_or_country_live": dict(sorted(state_live_counts.items(), key=lambda x: x[1], reverse=True)),
        "dead_reasons": dict(sorted(dead_reasons.items(), key=lambda x: x[1], reverse=True)),
    }
    fresh_write_json(OUTPUT_STATUS_JSON, status_payload)

    print(
        f"\nDONE in {elapsed}s | Live: {live_count} (Slow: {len(slow_list)}, Speed: {len(speed_list)}, "
        f"3-Strike Kept: {grace_kept_count}) | Dead: {dead_count}"
    )
    for lg, st in lang_stats.items():
        print(f"  - {lg}: {st['live']}/{st['total']} live ({lang_ranges.get(lg, '-')})")

    if not updated_live:
        raise RuntimeError(f"Only {live_count} channels passed (< {MIN_PASS_THRESHOLD}). Kept old channels.json.")


if __name__ == "__main__":
    main()
