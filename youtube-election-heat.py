"""Collect a French YouTube election-attention snapshot using YouTube Data API v3."""
import argparse
import csv
import getpass
import json
import os
import re
import statistics
import sys
import unicodedata
from datetime import date, datetime, time, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Declared candidates for 2027 as of 27 Nov 2026 (none official until the Constitutional
# Council's list, expected 16 March 2027). Aliases are matched on accent-free, lowercase titles;
# surnames that are also common words or names use the full name.
CANDIDATES = {
    # Far left
    "Nathalie Arthaud": "arthaud",
    "Anasse Kazib": "kazib",
    "Selma Labib": "selma labib",
    # Left
    "Karim Bouamrane": "bouamrane",
    "Bernard Cazeneuve": "cazeneuve",
    "Raphaël Glucksmann": "glucksmann",
    "Jean-Luc Mélenchon": "melenchon",
    "Fabien Roussel": "fabien roussel",
    # Ecologists
    "Delphine Batho": "batho",
    "Erwan Rohou": "erwan rohou",
    "Marine Tondelier": "tondelier",
    # Centre
    "Gabriel Attal": "gabriel attal",
    "Olivier Becht": "olivier becht",
    "Édouard Philippe": "edouard philippe",
    # Right
    "Xavier Bertrand": "xavier bertrand",
    "Dominique de Villepin": "villepin",
    "Nicolas Dupont-Aignan": "dupont aignan",
    "David Lisnard": "lisnard",
    "Gilles Platret": "platret",
    "Bruno Retailleau": "retailleau",
    # Far right (Jordan Bardella runs on Marine Le Pen's ticket, not as a candidate)
    "Marine Le Pen": "marine le pen",
    "Florian Philippot": "philippot",
    "Éric Zemmour": "zemmour",
    # Other
    "François Asselineau": "asselineau",
    "Augustin Billetdoux": "billetdoux",
    "Juan Branco": "juan branco",
    "Sylvain Durif": "sylvain durif",
    "Clara Egger": "clara egger",
    "Francis Lalanne": "francis lalanne",
    "Jean-François Legendre": "jean francois legendre",
    "Mira Markovic": "mira markovic",
    "Benoît Mathieu": "benoit mathieu",
    "Antoine Mikolajczak": "mikolajczak",
    "Manolo Mlekuz": "mlekuz",
    "Natacha Polony": "polony",
    "Teddy Riner": "teddy riner",
}
# "@CNEWS" is left out: it resolves to a Taiwanese channel ("CNEWS匯流新聞網"), not the French CNEWS.
# RTL is @rtl_france. LCP - Assemblée nationale has no usable handle, so it is listed by channel ID.
CHANNELS = [
    "@franceinfo", "@FRANCE24", "@BFMTV", "@TF1INFO", "@LCI",
    "@rtl_france", "@lemondefr", "@LeFigaro", "@Mediapart",
    "@PublicSenat", "UCHGFbA0KWBgf6gMbyUCZeCQ",
    "@hugodecrypteactus", "@GaspardG", "@Clemovitch", "@JeanMassiet", "@lemedia-tv",
]
BASE_URL = "https://www.googleapis.com/youtube/v3/"


def api_request(resource, key, **params):
    request = Request(BASE_URL + resource + "?" + urlencode(params),
                      headers={"X-Goog-Api-Key": key})
    try:
        with urlopen(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as error:
        try:
            details = json.load(error).get("error", {})
            reasons = ", ".join(item.get("reason", "") for item in details.get("errors", []))
            reason = reasons or details.get("status", "")
        except (ValueError, AttributeError):
            reason = ""
        raise RuntimeError(f"YouTube {resource}: HTTP {error.code} {reason}") from None
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"YouTube {resource}: network request failed ({type(error).__name__})") from None


def normalize(value):
    plain = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def match_candidates(title):
    normalized = normalize(title)
    return [
        name for name, alias in CANDIDATES.items()
        if re.search(r"\b" + re.escape(alias) + r"\b", normalized)
    ]


def utc_string(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def collect_ids(key, handles, start, end, page_limit):
    ids = set()
    coverage = []
    for handle in handles:
        lookup = {"id": handle} if handle.startswith("UC") else {"forHandle": handle}
        channels = api_request("channels", key, part="id,snippet", **lookup).get("items", [])
        if not channels:
            coverage.append({"handle": handle, "status": "unresolved", "channel_id": "",
                             "pages": 0, "search_video_ids": 0})
            continue
        channel_id = channels[0]["id"]
        token = None
        channel_ids = set()
        for page in range(1, page_limit + 1):
            request_params = dict(part="snippet", type="video", channelId=channel_id,
                                  q="présidentielle", regionCode="FR", relevanceLanguage="fr",
                                  publishedAfter=utc_string(start), publishedBefore=utc_string(end),
                                  order="date", maxResults=50)
            if token:
                request_params["pageToken"] = token
            response = api_request("search", key, **request_params)
            channel_ids.update(item["id"]["videoId"] for item in response.get("items", []))
            token = response.get("nextPageToken")
            if not token:
                break
        ids.update(channel_ids)
        coverage.append({"handle": handle, "status": "page_cap" if token else "ok",
                         "channel_id": channel_id, "pages": page,
                         "search_video_ids": len(channel_ids)})
    return sorted(ids), coverage


def get_videos(ids, key, start, end):
    for offset in range(0, len(ids), 50):
        response = api_request("videos", key, part="snippet,statistics,liveStreamingDetails",
                               id=",".join(ids[offset:offset + 50]))
        collected = utc_string(datetime.now(timezone.utc))
        for item in response.get("items", []):
            snippet = item["snippet"]
            published = datetime.fromisoformat(snippet["publishedAt"].replace("Z", "+00:00"))
            if not start <= published < end:
                continue
            if "liveStreamingDetails" in item:
                continue
            stats = item.get("statistics", {})
            candidates = match_candidates(snippet["title"])
            yield {
                "video_id": item["id"],
                "channel": snippet["channelTitle"],
                "channel_id": snippet["channelId"],
                "published_utc": utc_string(published),
                "collected_utc": collected,
                "title": snippet["title"],
                "title_hashtags": "|".join(re.findall(r"(?<!\w)#\w+", snippet["title"])),
                "candidates": "|".join(candidates),
                "views": int(stats["viewCount"]) if "viewCount" in stats else None,
                "likes": int(stats["likeCount"]) if "likeCount" in stats else None,
                "comments": int(stats["commentCount"]) if "commentCount" in stats else None,
            }


def summarize(videos):
    for candidate in CANDIDATES:
        matches = [video for video in videos if candidate in video["candidates"].split("|")]
        views = [video["views"] for video in matches if video["views"] is not None]
        comments = [video["comments"] for video in matches if video["comments"] is not None]
        likes = [video["likes"] for video in matches if video["likes"] is not None]
        yield {
            "candidate": candidate,
            "title_mentions": len(matches),
            "channels": len({video["channel_id"] for video in matches}),
            "median_video_views": statistics.median(views) if views else None,
            "videos_with_views": len(views),
            "median_video_comments": statistics.median(comments) if comments else None,
            "videos_with_comments": len(comments),
            "median_video_likes": statistics.median(likes) if likes else None,
            "videos_with_likes": len(likes),
        }


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="Paris date, inclusive")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="Paris date, exclusive")
    parser.add_argument("--channel", action="append", help="Repeat to override the default news panel")
    parser.add_argument("--max-pages", type=int, choices=range(1, 6), default=2, metavar="1-5")
    parser.add_argument("--output", type=Path, required=True, help="New folder for the three CSVs")
    args = parser.parse_args()
    if args.start >= args.end:
        parser.error("--end must be after --start")
    if args.output.exists():
        parser.error("--output must be a new folder")
    try:
        paris = ZoneInfo("Europe/Paris")
    except ZoneInfoNotFoundError:
        parser.error("Paris time zone data missing. Install it with: python -m pip install tzdata")
    start = datetime.combine(args.start, time.min, paris)
    end = datetime.combine(args.end, time.min, paris)
    key = os.environ.get("YOUTUBE_API_KEY") or getpass.getpass("YouTube Data API key: ").strip()
    if not key:
        parser.error("A YouTube Data API key is required")
    ids, coverage = collect_ids(key, args.channel or CHANNELS, start, end, args.max_pages)
    videos = list(get_videos(ids, key, start, end))
    ranking = sorted(summarize(videos), key=lambda row: (-row["title_mentions"], row["candidate"]))
    args.output.mkdir(parents=True)
    write_csv(args.output / "videos.csv",
              ["video_id", "channel", "channel_id", "published_utc", "collected_utc",
               "title", "title_hashtags", "candidates", "views", "likes", "comments"], videos)
    write_csv(args.output / "candidate_summary.csv", list(ranking[0]), ranking)
    write_csv(args.output / "coverage.csv", list(coverage[0]), coverage)
    for row in ranking:
        print(f"{row['title_mentions']:3} videos  {row['candidate']}")
    print(f"Analyzed {len(videos)} videos. Check coverage.csv for unresolved channels or page caps.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(str(exc))

