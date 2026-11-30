"""Source I: GET /user/followers (every page, ETag per page).

The follower diff needs the complete login set: comparing partial pages
(e.g. first + last) turns a shrinking count into false "new follower"
events, because people from the middle shift onto the compared pages.
Above FOLLOWER_CAP the set is not fetched and follower events are skipped.
"""

from __future__ import annotations

from ..httpclient import API, next_link
from ..sanitize import clean_login

URL = API + "/user/followers?per_page=100"
PER_PAGE = 100
FOLLOWER_CAP = 5000
MAX_PAGES = FOLLOWER_CAP // PER_PAGE
KV_LINKS = "followers_next_links"  # page url -> rel="next" url ("" = last page)


def _logins(data) -> list:
    out = []
    for u in data if isinstance(data, list) else []:
        if isinstance(u, dict):
            login = clean_login(u.get("login"))
            if login:
                out.append(login)
    return out


def fetch(client, count=None, store=None) -> tuple[list, bool]:
    """(logins, complete). complete is False when the account has more than
    FOLLOWER_CAP followers; the caller must then not derive events from it.
    Any page failure raises, so a partial set is never returned as complete.

    A 304 answer may carry no Link header, so each page's rel="next" is kept
    (in kv_state, beside the page's http_cache entry) and reused on a 304.
    If a run that reused any 304 page comes out smaller than the stored set,
    every page is fetched again unconditionally before trusting it."""
    if isinstance(count, int) and count > FOLLOWER_CAP:
        return [], False
    links = store.kv_get(KV_LINKS, {}) if store is not None else {}
    if not isinstance(links, dict):
        links = {}
    out, complete, any_304, seen_links = _walk(client, links, conditional=True)
    if complete and any_304 and store is not None and len(out) < len(store.followers_all()):
        out, complete, _any, seen_links = _walk(client, {}, conditional=False)
    if store is not None and complete:
        store.kv_set(KV_LINKS, seen_links)
    return out, complete


def _walk(client, links: dict, conditional: bool):
    logins: list = []
    seen_links: dict = {}
    url = URL
    complete = False
    any_304 = False
    for _ in range(MAX_PAGES):
        res = client.get(url, conditional=conditional)
        if res.not_modified:
            any_304 = True
            nxt = next_link(res.headers)
            if nxt is None:
                if url not in links:
                    # 304 for a page whose next link we never stored (older
                    # version): fetch it in full to learn whether more follow
                    res = client.get(url, conditional=False)
                    nxt = next_link(res.headers)
                else:
                    nxt = links[url] or None
        else:
            nxt = next_link(res.headers)
        logins.extend(_logins(res.data))
        seen_links[url] = nxt or ""
        url = nxt
        if not url:
            complete = True
            break
    seen, out = set(), []
    for x in logins:
        if x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    if len(out) > FOLLOWER_CAP:
        complete = False
    return out, complete, any_304, seen_links
