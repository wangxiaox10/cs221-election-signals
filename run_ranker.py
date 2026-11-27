"""
Fetch recent videos from a list of YouTube channels and rank candidates.

Usage:
    export YOUTUBE_API_KEY=...            # Google Cloud console → YouTube Data API v3 → API key
    python run_ranker.py --days 30 --per-channel 200 --save videos.json
    python run_ranker.py --load videos.json --polls polls.json   # re-rank offline, compare with polls

polls.json (fill with published poll figures, e.g. an average of recent polls):
    {"Marine Le Pen": 0, "Jean-Luc Mélenchon": 0, ...}

Quota: uses channels.list + playlistItems.list + videos.list (1 unit per call each),
not search.list (100 units), so 17 channels × 200 videos ≈ 100 units of the 10,000/day default.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from candidate_ranker import CandidateRanker, calibrate, print_report

API = "https://www.googleapis.com/youtube/v3/"

CHANNELS = [
    "@franceinfo", "@FRANCE24", "@BFMTV", "@TF1INFO", "@LCI", "@CNEWS",
    "@RTLFrance", "@lemondefr", "@LeFigaro", "@Mediapart",
    "@PublicSenat", "@LCP",
    "@hugodecrypteactus", "@GaspardG", "@Clemovitch", "@JeanMassiet", "@lemedia-tv",
]


def get(endpoint, **params):
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def uploads_playlist(handle):
    items = get("channels", part="contentDetails", forHandle=handle.lstrip("@")).get("items", [])
    if not items:
        print(f"  ! handle not found: {handle}", file=sys.stderr)
        return None
    return items[0]["contentDetails"]["relatedPlaylists"]["uploads"]


def recent_video_ids(playlist, since, limit):
    ids, token = [], None
    while len(ids) < limit:
        page = get("playlistItems", part="contentDetails", playlistId=playlist,
                   maxResults=50, **({"pageToken": token} if token else {}))
        for it in page.get("items", []):
            published = it["contentDetails"].get("videoPublishedAt")
            if published and datetime.fromisoformat(published.replace("Z", "+00:00")) < since:
                return ids                      # uploads playlist is newest-first
            ids.append(it["contentDetails"]["videoId"])
        token = page.get("nextPageToken")
        if not token:
            break
    return ids[:limit]


def fetch_videos(ids):
    out = []
    for i in range(0, len(ids), 50):
        out += get("videos", part="snippet,statistics", id=",".join(ids[i:i + 50])).get("items", [])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--per-channel", type=int, default=200)
    ap.add_argument("--save"), ap.add_argument("--load"), ap.add_argument("--polls")
    args = ap.parse_args()

    if args.load:
        videos = json.load(open(args.load, encoding="utf-8"))
    else:
        if "YOUTUBE_API_KEY" not in os.environ:
            sys.exit("set YOUTUBE_API_KEY first")
        since = datetime.now(timezone.utc) - timedelta(days=args.days)
        videos = []
        for h in CHANNELS:
            pl = uploads_playlist(h)
            if pl:
                ids = recent_video_ids(pl, since, args.per_channel)
                videos += fetch_videos(ids)
                print(f"  {h:<22} {len(ids)} videos", file=sys.stderr)
        if args.save:
            json.dump(videos, open(args.save, "w", encoding="utf-8"), ensure_ascii=False)

    ranking = CandidateRanker().rank(videos)
    calib = calibrate(ranking, json.load(open(args.polls, encoding="utf-8"))) if args.polls else None
    print_report(ranking, calib)


if __name__ == "__main__":
    main()
