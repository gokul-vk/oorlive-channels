#!/usr/bin/env python3
"""
OorLive Automated MPEG-TS & MPEG-DASH Live Checker + Backup URL Manager.
- Strips tracking '?origin=github.com/...' while preserving stream tokens
- Verifies real 188-byte MPEG-TS sync packets (0x47), fMP4, and MPEG-DASH (.mpd)
- 15s timeout with automatic retry for slow Indian servers & relaxed TLS fallback
- Supports exclude.txt and force_keep.txt (for India-only geo-blocked streams)
- Merges duplicate channels into primary URL + backupUrls and auto-promotes backups
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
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

TIMEOUT = float(os.getenv("CHECK_TIMEOUT", "15"))
WORKERS = int(os.getenv("CHECK_WORKERS", "32"))
MIN_GOOD = int(os.getenv("MIN_GOOD_CHANNELS", "10"))
ALLOW_INSECURE_SSL = os.getenv("ALLOW_INSECURE_SSL", "true").lower() in ("1", "true", "yes")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13; TV) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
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
    """Remove tracking '?origin=github.com/...' while preserving tokens and other params."""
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


def fetch_bytes(url: str, max_bytes: int = 131072, retries: int = 1) -> tuple[bytes, str]:
    """Fetch bytes safely with redirect validation, retry on timeout/5xx, and SSL fallback."""
    if not safe_url(url):
        raise ValueError("Unsafe URL")

    def _open(ctx):
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as resp:
            final_url = resp.geturl()
            if not safe_url(final_url):
                raise ValueError("Unsafe redirect target")
            if resp.status not in (200, 206):
                raise ValueError(f"HTTP {resp.status}")
            return resp.read(max_bytes), final_url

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
            if ALLOW_INSECURE_SSL and isinstance(err.reason, ssl.SSLError):
                try:
                    return _open(SSL_RELAXED)
                except Exception as ssl_err:
                    last_err = ssl_err
                    if attempt < retries and isinstance(ssl_err, (TimeoutError, socket.timeout)):
                        continue
                    raise ssl_err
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
    """Verify fMP4/CMAF box headers for modern Media3 ExoPlayer HLS streams."""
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


def extract_segments(manifest: str, base_url: str) -> tuple[list[str], bool]:
    """Extract near-tail segment URLs from a media playlist without requiring .ts extension."""
    if "#EXT-X-TARGETDURATION:" not in manifest or "#EXTINF:" not in manifest:
        return [], False

    is_fmp4 = "#EXT-X-MAP:" in manifest
    for line in manifest.splitlines():
        if line.startswith("#EXT-X-KEY:") and not re.search(r"METHOD=NONE\b", line, re.I):
            return [], False  # Skip DRM/AES-encrypted streams

    lines = [ln.strip() for ln in manifest.splitlines() if ln.strip()]
    segments = []
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF:") and i + 1 < len(lines):
            nxt = lines[i + 1]
            if not nxt.startswith("#"):
                seg_url = urllib.parse.urljoin(base_url, nxt)
                if safe_url(seg_url):
                    segments.append(seg_url)

    candidates = segments[-3:-1] or segments[-1:]
    return candidates, is_fmp4


def inspect_stream(url: str, channel_name: str = "") -> tuple[bool, str, str]:
    """
    Check if a stream URL delivers live MPEG-TS, fMP4, or valid MPEG-DASH (.mpd).
    Returns: (is_live, quality_label, reason)
    """
    try:
        raw, final_url = fetch_bytes(url, max_bytes=131072, retries=1)
    except urllib.error.HTTPError as e:
        return False, "LIVE", f"HTTP {e.code}"
    except Exception as e:
        return False, "LIVE", str(e)[:80]

    text = raw.decode("utf-8-sig", errors="replace").lstrip()

    # Case 1: MPEG-DASH (.mpd) XML manifest
    if re.search(r"<MPD\b", text[:2048], re.I):
        if re.search(r"<(Period|AdaptationSet|Representation)\b", text, re.I):
            heights = [int(h) for h in re.findall(r'\bheight=["\'](\d+)["\']', text, re.I)]
            max_h = max(heights) if heights else 0
            return True, resolution_label(max_h, channel_name), "OK (MPEG-DASH)"
        return False, "LIVE", "Invalid MPD manifest"

    # Case 2: Direct raw MPEG-TS stream (non-HLS)
    if not text.startswith("#EXTM3U"):
        if valid_mpeg_ts(raw):
            return True, resolution_label(0, channel_name), "OK (Direct TS)"
        return False, "LIVE", "Not #EXTM3U, MPD or MPEG-TS"

    # Case 3: HLS Master or Media Playlist
    max_height = 0
    if "#EXT-X-STREAM-INF:" in text:
        variant_urls, max_height = parse_master_variants(text, final_url)
        if not variant_urls:
            return False, "LIVE", "No playable variants"
    else:
        variant_urls = [final_url]

    quality = resolution_label(max_height, channel_name)

    last_reason = "No valid segments"
    for v_url in variant_urls:
        try:
            if v_url == final_url:
                media_text, media_base = text, final_url
            else:
                v_raw, media_base = fetch_bytes(v_url, max_bytes=131072, retries=1)
                media_text = v_raw.decode("utf-8-sig", errors="replace").lstrip()

            segments, is_fmp4 = extract_segments(media_text, media_base)
            if not segments:
                last_reason = "Empty or encrypted playlist"
                continue

            for seg in segments:
                try:
                    seg_bytes, _ = fetch_bytes(seg, max_bytes=1316, retries=0)
                    if is_fmp4 and valid_fmp4(seg_bytes):
                        return True, quality, "OK (fMP4)"
                    if valid_mpeg_ts(seg_bytes):
                        return True, quality, "OK (MPEG-TS)"
                    last_reason = "Invalid segment bytes"
                except urllib.error.HTTPError as e:
                    last_reason = f"Segment HTTP {e.code}"
                except Exception as e:
                    last_reason = f"Segment error: {str(e)[:50]}"
        except urllib.error.HTTPError as e:
            last_reason = f"Variant HTTP {e.code}"
        except Exception as e:
            last_reason = f"Variant error: {str(e)[:50]}"

    return False, quality, last_reason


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


def check_channel_entry(entry: dict) -> dict:
    """Test primary + backup URLs for one channel and promote working backup if needed."""
    name = get_channel_name(entry)
    candidates = entry["_candidates"]
    working = []
    errors = []
    detected_quality = str(entry.get("quality") or "LIVE")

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
    print(f"Checking {len(candidates)} unique channels with {WORKERS} workers (timeout={TIMEOUT}s)...", flush=True)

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
    }
    OUT_STATUS.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
