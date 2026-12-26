"""Hand-written connector that follows the interface contract. Used to test the harness."""

import time

import httpx

ENDPOINTS = {
    "list_posts": {"method": "GET", "url": "https://api.example.com/posts", "operation": "list"},
    "get_post": {"method": "GET", "url": "https://api.example.com/posts/{id}", "operation": "get"},
}


class ConnectorError(Exception):
    pass


class NotFoundError(ConnectorError):
    pass


class AuthError(ConnectorError):
    pass


class RateLimitError(ConnectorError):
    pass


class Connector:
    def __init__(self, credentials=None, base_url=None, timeout=30.0, max_retries=3):
        self.http = httpx.Client(timeout=timeout)
        self.max_retries = max_retries

    def _get(self, endpoint, params):
        url = ENDPOINTS[endpoint]["url"]
        query = dict(params or {})
        for name in list(query):
            if "{" + name + "}" in url:
                url = url.replace("{" + name + "}", str(query.pop(name)))
        for attempt in range(self.max_retries + 1):
            r = self.http.get(url, params=query)
            if r.status_code != 429 or attempt == self.max_retries:
                break
            time.sleep(float(r.headers.get("Retry-After", 1)))
        if r.status_code == 404:
            raise NotFoundError("not found")
        if r.status_code in (401, 403):
            raise AuthError("bad credentials")
        if r.status_code == 429:
            raise RateLimitError("rate limited")
        r.raise_for_status()
        return r.json()

    def list_pages(self, endpoint, params=None, max_pages=None):
        page = int((params or {}).get("page", 1))
        done = 0
        while max_pages is None or done < max_pages:
            records = self._get(endpoint, {**(params or {}), "page": page})
            if not records:
                return
            yield records
            page += 1
            done += 1

    def list(self, endpoint, params=None, limit=None):
        n = 0
        for page in self.list_pages(endpoint, params):
            for record in page:
                if limit is not None and n >= limit:
                    return
                yield record
                n += 1

    def get(self, endpoint, params=None):
        return self._get(endpoint, params)

    def create(self, endpoint, data, params=None):
        raise ConnectorError("read-only API")
