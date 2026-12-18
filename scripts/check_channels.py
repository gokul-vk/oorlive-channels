import concurrent.futures
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

INPUT_RAW_FILE = Path("sources/channels_raw.json")
DUPLICATES_FILE = Path("sources/duplicates.json")
OUTPUT_LIVE_JSON = Path("channels.json")
OUTPUT_STATUS_JSON = Path("status.json")
OUTPUT_LIVE_BY_LANG_DIR = Path("live_by_language")

MAX_WORKERS = 35
REQUEST_TIMEOUT = 8
MIN_PASS_THRESHOLD = 10  # பாதுகாப்பு: நெட்வொர்க் பிழையால் 0 சேனல்கள் வந்தால் பழைய channels.json அழியாது

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Connection": "close",
}

# பல லோக்கல் TV சர்வர்களில் SSL சர்டிபிகேட் காலாவதியாகியிருக்கும்; அவற்றையும் சரியாகச் சோதிக்க:
SSL_CTX = ssl._create_unverified_context()


def fetch_bytes(url: str, max_bytes: int = 16384, timeout: int = REQUEST_TIMEOUT) -> tuple[int, str, bytes, str]:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        status = getattr(resp, "status", 200)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        data = resp.read(max_bytes)
        return status, ctype, data, final_url


def detect_quality_from_m3u8(text: str) -> str:
    heights = [int(h) for _, h in re.findall(r"RESOLUTION=\s*(\d+)x(\d+)", text, flags=re.IGNORECASE)]
    if heights:
        max_h = max(heights)
        return "HD" if max_h >= 720 else "SD"
    return "LIVE"


def extract_first_uri(m3u8_text: str, base_url: str) -> str:
    for line in m3u8_text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return urllib.parse.urljoin(base_url, line)
    return ""


def check_single_channel(ch: dict) -> tuple[dict, bool, str, str]:
    """ஒரு சேனலின் ஸ்ட்ரீம் உண்மையில் ஓடுகிறதா என ஆழமாகச் சோதிக்கும்."""
    url = (ch.get("url") or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return ch, False, "LIVE", "invalid_url"

    try:
        status, ctype, data, final_url = fetch_bytes(url, max_bytes=32768)
        if status >= 400 or not data:
            return ch, False, "LIVE", f"http_{status}"

        # HTML பிழைப் பக்கத்தை ஸ்ட்ரீம் எனத் தவறாக எடுக்காமல் தடுத்தல்
        head_lower = data[:300].decode("utf-8", errors="ignore").lower().lstrip()
        if head_lower.startswith(("<!doctype html", "<html")):
            return ch, False, "LIVE", "html_response"

        # 1. HLS (.m3u8) ஸ்ட்ரீம் ஆழமான சோதனை
        if "#extm3u" in head_lower or ".m3u8" in final_url.lower():
            text = data.decode("utf-8", errors="ignore")
            if "#EXTM3U" not in text:
                return ch, False, "LIVE", "invalid_m3u8"

            quality = detect_quality_from_m3u8(text)

            # Master playlist என்றால் உள்ளே உள்ள Variant playlist-ஐச் சோதிக்கும்
            if "#EXT-X-STREAM-INF" in text:
                variant_url = extract_first_uri(text, final_url)
                if not variant_url:
                    return ch, False, quality, "empty_master_playlist"
                v_status, _, v_data, v_final = fetch_bytes(variant_url, max_bytes=32768)
                if v_status >= 400 or not v_data:
                    return ch, False, quality, f"variant_http_{v_status}"
                text = v_data.decode("utf-8", errors="ignore")
                final_url = v_final

            # Media playlist-ல் குறைந்தது ஒரு வீடியோ செக்மென்ட் (.ts / .m4s) உள்ளதா & டேட்டா வருகிறதா எனச் சரிபார்க்கும்
            seg_url = extract_first_uri(text, final_url)
            if not seg_url:
                return ch, False, quality, "no_media_segment"

            s_status, _, s_data, _ = fetch_bytes(seg_url, max_bytes=4096)
            if s_status >= 400 or len(s_data) < 128:
                return ch, False, quality, "dead_segment"

            return ch, True, quality, "ok_hls"

        # 2. MPEG-DASH (.mpd) சோதனை
        if "<mpd" in head_lower or ".mpd" in final_url.lower():
            if "<mpd" in head_lower:
                return ch, True, "HD", "ok_mpd"
            return ch, False, "LIVE", "invalid_mpd"

        # 3. நேரடி வீடியோ/ஆடியோ ஸ்ட்ரீம்
        if any(t in ctype for t in ("video/", "audio/", "application/octet-stream", "mpegurl")):
            if len(data) >= 512:
                return ch, True, "LIVE", "ok_stream"

        return ch, False, "LIVE", "unknown_content"

    except urllib.error.HTTPError as e:
        return ch, False, "LIVE", f"http_{e.code}"
    except Exception as e:
        return ch, False, "LIVE", type(e).__name__


def write_github_summary(
    total: int,
    live_count: int,
    dead_count: int,
    dup_count: int,
    lang_stats: dict,
    elapsed: float,
    updated_live_file: bool,
) -> None:
    """GitHub Actions Summary பக்கத்தில் நேரடி அட்டவணை உருவாக்கும்."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = [
        "## OorLive Channel Check Report",
        "",
        f"- **மொத்த சேனல்கள் (Checked):** `{total}`",
        f"- **ஓடும் சேனல்கள் (Live):** `{live_count}`",
        f"- **ஓடாத சேனல்கள் (Dead):** `{dead_count}`",
        f"- **டூப்ளிகேட் பிரிக்கப்பட்டவை (Duplicates):** `{dup_count}`",
        f"- **செக் செய்த நேரம்:** `{elapsed:.1f}s`",
        f"- **`channels.json` அப்டேட் நிலை:** `{'Updated' if updated_live_file else 'Skipped (Below minimum threshold)'}`",
        "",
        "### மொழி வாரியான விவரம் (Language Breakdown)",
        "",
        "| மொழி (Language) | மொத்தம் (Total) | Live (ஓடும்) | Dead (ஓடாதவை) | மாவட்டம் உள்ளவை | General (பொது) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for lang, st in sorted(lang_stats.items(), key=lambda x: x[1]["live"], reverse=True):
        lines.append(
            f"| **{lang}** | {st['total']} | {st['live']} | {st['dead']} | {st['with_district']} | {st['general']} |"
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

    print(f"Starting deep live check for {total} channels with {MAX_WORKERS} workers...")

    results = [None] * total
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {executor.submit(check_single_channel, ch): idx for idx, ch in enumerate(channels)}
        for future in concurrent.futures.as_completed(future_map):
            idx = future_map[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                results[idx] = (channels[idx], False, "LIVE", str(e))

    live_channels = []
    dead_reasons: dict[str, int] = {}
    lang_stats: dict[str, dict] = {}
    live_by_lang: dict[str, list] = {}

    for ch, is_live, quality, reason in results:
        lang = (ch.get("language") or "Unknown").strip()
        region = (ch.get("region") or "").strip()
        is_general = region.lower() in {"", "general", "பொது", "unknown"}

        st = lang_stats.setdefault(lang, {"total": 0, "live": 0, "dead": 0, "with_district": 0, "general": 0})
        st["total"] += 1

        if is_live:
            st["live"] += 1
            if is_general:
                st["general"] += 1
            else:
                st["with_district"] += 1

            live_entry = {
                "id": str(len(live_channels) + 1),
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
                "quality": quality,
            }
            live_channels.append(live_entry)

            lang_slug = re.sub(r"[^a-z0-9]+", "_", lang.lower()).strip("_") or "other"
            live_by_lang.setdefault(lang_slug, []).append(live_entry)
        else:
            st["dead"] += 1
            dead_reasons[reason] = dead_reasons.get(reason, 0) + 1

    live_count = len(live_channels)
    dead_count = total - live_count
    elapsed = time.time() - start_time

    # பாதுகாப்பு சோதனை: மிகக் குறைவான சேனல்கள் மட்டுமே பாஸ் ஆனால் பழைய channels.json-ஐ பாதுகாக்கும்
    updated_live_file = False
    if live_count >= MIN_PASS_THRESHOLD:
        OUTPUT_LIVE_JSON.write_text(
            json.dumps(live_channels, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        OUTPUT_LIVE_BY_LANG_DIR.mkdir(parents=True, exist_ok=True)
        for lang_slug, items in sorted(live_by_lang.items()):
            (OUTPUT_LIVE_BY_LANG_DIR / f"{lang_slug}.json").write_text(
                json.dumps(items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        updated_live_file = True

    status_payload = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "checked_total": total,
        "live": live_count,
        "dead": dead_count,
        "duplicates_separated": dup_count,
        "duration_seconds": round(elapsed, 1),
        "channels_json_updated": updated_live_file,
        "by_language": lang_stats,
        "dead_reasons": dict(sorted(dead_reasons.items(), key=lambda x: x[1], reverse=True)),
    }
    OUTPUT_STATUS_JSON.write_text(
        json.dumps(status_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    write_github_summary(total, live_count, dead_count, dup_count, lang_stats, elapsed, updated_live_file)

    if not updated_live_file:
        raise RuntimeError(f"Only {live_count} channels passed (< {MIN_PASS_THRESHOLD} minimum). Kept old channels.json.")


if __name__ == "__main__":
    main()
