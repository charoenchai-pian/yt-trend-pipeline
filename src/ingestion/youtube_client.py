"""Small wrapper around the YouTube Data API v3.

Every API call goes through YouTubeClient._get(), so quota counting
and error handling live in one place.
"""
import logging
import random
import time

import requests

log = logging.getLogger(__name__)

BASE_URL = "https://www.googleapis.com/youtube/v3"

# Quota units per call (https://developers.google.com/youtube/v3/determine_quota_cost)
QUOTA_COST = {"search": 100, "videos": 1, "channels": 1}

# Temporary problems worth retrying: Google-side errors and "slow down" signals.
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}


class QuotaExceededError(Exception):
    """Daily quota is used up. Retrying won't help until the quota resets (midnight Pacific time) ~2pm in thai."""


class YouTubeAPIError(Exception):
    """Any other API error. The message never contains the API key."""


class YouTubeClient:
    def __init__(self, api_key: str, timeout: float = 15, max_retries: int = 4):
        if not api_key:
            raise ValueError("YOUTUBE_API_KEY is empty. Check your .env file.")
        self.session = requests.Session()
        # Send the key in a header, not in the URL, so it never shows up in error messages or logs.
        self.session.headers["X-goog-api-key"] = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.quota_used = 0

    def _get(self, endpoint: str, params: dict) -> dict:
        for attempt in range(self.max_retries + 1):
            is_last = attempt == self.max_retries

            # 1) Send the request. Network failures get no response, so there's nothing to inspect.
            try:
                resp = self.session.get(f"{BASE_URL}/{endpoint}", params=params, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as e:
                if is_last:
                    raise YouTubeAPIError(f"{endpoint}: network error after {attempt + 1} attempts") from e
                self._backoff(attempt, endpoint, type(e).__name__)
                continue

            # 2) We got a response, so the call counts against quota (even if it failed).
            self.quota_used += QUOTA_COST[endpoint]
            if resp.ok:
                return resp.json()

            # 3) Decide: stop, retry, or give up.
            reason = _error_reason(resp)
            if reason in QUOTA_REASONS:
                raise QuotaExceededError(f"{endpoint}: daily quota exceeded")
            retryable = resp.status_code in RETRY_STATUS or reason in RETRY_REASONS
            if retryable and not is_last:
                self._backoff(attempt, endpoint, f"HTTP {resp.status_code} {reason}")
                continue
            raise YouTubeAPIError(f"{endpoint}: HTTP {resp.status_code} ({reason})")

    def _backoff(self, attempt: int, endpoint: str, why: str) -> None:
        """Wait 1, 2, 4, 8 ... seconds (capped at 60) plus random jitter, then let the loop retry."""
        wait = min(60, 2 ** attempt) + random.uniform(0, 1)
        log.warning("%s failed (%s). Retry %d/%d in %.1fs", endpoint, why, attempt + 1, self.max_retries, wait)
        time.sleep(wait)
    #Jitter: สุ่มบวกเวลาเพิ่มอีกเล็กน้อย เช่น 0–1 วินาที ถ้ามี client หลายพันตัวที่พังพร้อมกัน แล้วทุกตัวรอเท่ากันเป๊ะ ก็จะกลับมายิงพร้อมกันอีกรอบ (ปัญหานี้เรียกว่า thundering herd) การสุ่มเวลาเพิ่มทำให้แต่ละตัวกลับมายิงไม่พร้อมกัน

    def search_videos(
        self,
        query: str,
        published_after: str,
        category_id: str | None = None,
        max_pages: int = 2,
    ) -> list[dict]:
        """Discover recent Thai Shorts for one keyword. EXPENSIVE: 100 quota units PER PAGE.

        published_after: RFC 3339 timestamp, e.g. "2026-11-01T00:00:00Z".
        Returns raw search items (each has item["id"]["videoId"] and item["snippet"]).
        """
        params = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "videoDuration": "short",      # under 4 minutes (the API has no "Shorts only" filter)
            "publishedAfter": published_after,
            "order": "viewCount",
            "regionCode": "TH",
            "maxResults": 50,              # API maximum per page
        }
        if category_id:
            params["videoCategoryId"] = category_id

        items: list[dict] = []
        for _ in range(max_pages):
            data = self._get("search", params)
            items.extend(data.get("items", []))
            next_token = data.get("nextPageToken")
            if not next_token:             # no more results: stop early and save quota
                break
            params["pageToken"] = next_token
        return items

    def get_videos(self, video_ids: list[str]) -> list[dict]:
        """Metadata + stats for up to 50 videos in ONE call (1 quota unit)."""
        _check_batch(video_ids, "videos.list")
        data = self._get("videos", {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(video_ids),
            "maxResults": 50,
        })
        return data.get("items", [])

    def get_channels(self, channel_ids: list[str]) -> list[dict]:
        """Title + subscriber/video/view counts for up to 50 channels in ONE call (1 quota unit)."""
        _check_batch(channel_ids, "channels.list")
        data = self._get("channels", {
            "part": "snippet,statistics",
            "id": ",".join(channel_ids),
            "maxResults": 50,
        })
        return data.get("items", [])


def _check_batch(ids: list[str], name: str) -> None:
    if not 1 <= len(ids) <= 50:
        raise ValueError(f"{name} needs 1-50 ids per call, got {len(ids)}")


def _error_reason(resp: requests.Response) -> str:
    """Pull 'reason' out of Google's error JSON, e.g. {"error": {"errors": [{"reason": "keyInvalid"}]}}."""
    try:
        return resp.json()["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError):
        return "unknown"
