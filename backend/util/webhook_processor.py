# util/webhook_processor.py

import ipaddress
import socket
import time
from functools import partial
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import urlparse

from backend.util.config import MUSIC_SOURCES, load_config
from backend.util.helper import YEAR_MATCH_TOLERANCE
from backend.util.imported_file import ImportedFile
from backend.util.instance_names import renamed_from
from backend.util.lidarr_cache_scope import poster_matched_lidarr
from backend.util.normalization import stored_title_key
from backend.util.plex import item_guids, plex_row, title_words, years_in_plex
from backend.util.plex_identity import ids_agree
from backend.util.plex_index import PlexMediaIndex

# Short-lived DNS cache for resolving a configured instance hostname (e.g. a
# Docker service name like "sonarr") to IP(s), so an inbound webhook's peer IP
# can be matched to the instance that sent it. A TTL keeps container-IP churn
# honest without doing a lookup on every webhook.
_DNS_CACHE: dict = {}
_DNS_TTL_SECONDS = 60

# Cache of an instance's self-reported `instanceName` (arr /system/status),
# keyed by URL. Used only to tell apart several instances that share a peer IP
# (same host, different listen ports) — the connection can't reveal the listen
# port, so the payload's instanceName is the disambiguator. Only successful
# lookups are cached, so a transient arr outage never suppresses a valid name.
_NAME_CACHE: dict = {}
_NAME_TTL_SECONDS = 300

# The payload's media block, and the *arr that sends it.
_MEDIA_BLOCKS = {"series": "sonarr", "movie": "radarr", "artist": "lidarr"}


def media_block_of(webhook_data: Dict[str, Any]) -> Optional[str]:
    """Which media block a payload has: "series", "movie" or "artist"."""
    return next((block for block in _MEDIA_BLOCKS if block in webhook_data), None)


def _same_title(theirs: str, ours: str) -> bool:
    """Compared as the uploader's index does, so the two agree on what Plex has."""
    key = stored_title_key(ours)
    return theirs.lower() == ours.lower() or bool(key and key == stored_title_key(theirs))


class _Lookup(NamedTuple):
    """A title to search Plex for, its year and Plex guid when known, and the *arr's ids, kind (movie, show, artist, album) and album artist of the import."""

    title: str
    year: Optional[int] = None
    guid: Optional[str] = None
    ids: Optional[Dict[str, Optional[str]]] = None
    kind: Optional[str] = None
    artist: Optional[str] = None

    def _same_id(self, item: Any) -> Optional[bool]:
        item._autoReload = False  # see plex_row
        return ids_agree(self.ids or {}, item_guids(item))

    def is_named(self, item: Any) -> bool:
        """Whether a found item has this title or an id of the import: Plex also finds it by its original title."""
        return _same_title(item.title, self.title) or bool(self._same_id(item))

    def is_item(self, item: Any) -> bool:
        """Whether a found item is the import: by its ids, else by title and year."""
        same_id = self._same_id(item)
        if same_id or not _same_title(item.title, self.title):
            return bool(same_id)
        year = getattr(item, "year", None)
        # Plex can have matched this very film wrongly: with another id only the exact year counts.
        if same_id is False:
            return year is not None and year == self.year
        return None in (self.year, year) or abs(year - self.year) <= YEAR_MATCH_TOLERANCE


def _lookups(title: str, year, plex_matches, ids, kind, artist) -> List[_Lookup]:
    """The *arr's title, and Plex's own (title, year, guid) for the items the snapshot matched by guid."""
    names = dict.fromkeys([(title, year, None), *map(tuple, plex_matches)])
    return [_Lookup(*name, ids, kind, artist) for name in names]


def _normalize_host(h):
    if not h:
        return h
    h = str(h).lower()
    if h in ("127.0.0.1", "::1", "localhost"):
        return "localhost"
    return h


def _resolve_ips(host: Optional[str]) -> frozenset:
    """Resolve ``host`` to a set of IP strings, with a short TTL cache.

    Returns the host itself when it is already an IP literal, and an empty set
    when it cannot be resolved — callers treat an empty set as "no match", never
    a crash, so a DNS blip fails closed rather than mis-routing.
    """
    if not host:
        return frozenset()
    try:
        ipaddress.ip_address(host)
        return frozenset({host})
    except ValueError:
        pass
    now = time.time()
    cached = _DNS_CACHE.get(host)
    if cached and cached[0] > now:
        return cached[1]
    try:
        ips = frozenset(info[4][0] for info in socket.getaddrinfo(host, None))
    except (OSError, UnicodeError):  # UnicodeError: a name that can't be a host name
        # Don't cache the failure — a blip would reject every webhook for this
        # host as NO_INSTANCE until the TTL expired.
        return frozenset()
    _DNS_CACHE[host] = (now + _DNS_TTL_SECONDS, ips)
    return ips


def _peer_is_trusted(peer_ip: Optional[str], trusted_proxies) -> bool:
    """True when ``peer_ip`` matches a configured trusted-proxy entry. Entries
    are IPs/CIDRs, or the token ``"private"`` for any RFC1918 / loopback /
    link-local address (the safe default for homelab Docker proxies)."""
    if not peer_ip:
        return False
    try:
        ip = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    for entry in trusted_proxies or []:
        e = (entry or "").strip().lower()
        if not e:
            continue
        if e == "private":
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                return True
            continue
        try:
            net = ipaddress.ip_network(e, strict=False)
        except ValueError:
            continue
        if ip.version == net.version and ip in net:
            return True
    return False


def resolve_client_host(peer_ip, forwarded_for, trusted_proxies):
    """The effective client IP for instance matching.

    Honors ``X-Forwarded-For`` only when the immediate peer is a trusted proxy,
    so a reverse proxy (Traefik/nginx/Caddy) forwards the arr's real IP instead
    of masking every webhook behind the proxy's own IP. Uses the left-most XFF
    entry (the original client). Falls back to the peer IP when there is no
    proxy, no XFF header, or the peer is not trusted — so a forged XFF from an
    untrusted (e.g. public) caller is ignored.
    """
    if not peer_ip or not forwarded_for:
        return peer_ip
    if not _peer_is_trusted(peer_ip, trusted_proxies):
        return peer_ip
    parts = [p.strip() for p in str(forwarded_for).split(",") if p.strip()]
    return parts[0] if parts else peer_ip


def _address(url) -> tuple:
    """A URL's (host, port, path) for comparing; all None when it can't be read."""
    try:
        parsed = urlparse(str(url or "").strip().lower())
        return _normalize_host(parsed.hostname), parsed.port, parsed.path.rstrip("/")
    except ValueError:
        return None, None, None


def _host_matches(url: Optional[str], norm_peer_host) -> bool:
    """True when the connection's (normalized) peer host is the same machine the
    configured ``url`` points at — by literal host equality first (IP-configured,
    same-host, or localhost) and then by DNS-resolving the configured hostname
    (a Docker service name resolves to the container IP the webhook came from)."""
    host = _address(url)[0]
    if not host or not norm_peer_host:
        return False
    if host == norm_peer_host:
        return True
    return any(_normalize_host(ip) == norm_peer_host for ip in _resolve_ips(host))


def _same_app(one: str, other: str) -> bool:
    """Whether two URLs reach one app; two names for one address may be two apps behind a proxy."""
    (a_host, a_port, a_path), (b_host, b_port, b_path) = _address(one), _address(other)
    # A URL with a path but no port goes through a proxy, to the app that has this path on its own port too.
    same_port = a_port == b_port or bool(a_path and None in (a_port, b_port))
    if not same_port or a_path != b_path:
        return False
    return _host_matches(one, b_host) or _host_matches(other, a_host)


def _running_entries(pool, entry) -> list:
    """The pool entries that are on for the same app as ``entry``."""
    return [c for c in pool if c[2].enabled and _same_app(c[2].url, entry[2].url)]


class WebhookProcessor:
    """
    Clean webhook processor that only handles validation and routing.
    Business logic is delegated to other components.

    Dedup lives in `db.webhook_cache` (persistent, restart-safe) and is
    handled at the API layer in `backend/api/webhooks.py` before a job is
    ever enqueued. This class only validates payloads and waits for Plex
    availability.
    """

    def __init__(self, logger):
        self.logger = logger
        self.config = load_config()
        general = getattr(self.config, "general", None)
        self.initial_delay = getattr(general, "webhook_initial_delay", 30)
        self.retry_delay = getattr(general, "webhook_retry_delay", 30)
        self.max_retries = getattr(general, "webhook_max_retries", 10)

    def _validate_webhook(
        self, webhook_data: dict, client_info: Optional[dict] = None
    ) -> dict:
        """
        Validate webhook and extract instance information.

        Args:
            webhook_data: Raw webhook data
            client_info: Client connection info

        Returns:
            dict: Validation result with instance info
        """
        log = self.logger.get_adapter("WEBHOOK")

        # Extract media block
        media_block, media_type, media_id = self._extract_media_block(webhook_data)
        if not media_block or not media_type or media_id is None:
            return {
                "success": False,
                "message": "Invalid webhook data - no media block found",
                "error_code": "INVALID_WEBHOOK_DATA",
            }

        # Find matching ARR instance (scoped to the payload's media type;
        # instanceName / applicationUrl break a same-IP, different-port tie).
        instance_info = self._find_arr_instance(
            client_info,
            media_type,
            webhook_data.get("instanceName"),
            webhook_data.get("applicationUrl"),
        )
        if not instance_info["found"]:
            if instance_info.get("disabled"):
                message = (
                    "Webhook ignored: the instance that sent it is turned off"
                    " in Settings → Instances, or not set up there"
                )
                return {"success": False, "disabled": True, "message": message}
            log.error("No matching ARR instance found")
            return {
                "success": False,
                "message": "No matching ARR instance found",
                "error_code": "NO_INSTANCE",
            }

        name = instance_info["name"]
        if media_type == "artist" and name not in poster_matched_lidarr(self.config):
            message = f"Webhook ignored: {name} is not selected under Instances in Poster Renamerr"
            return {"success": False, "disabled": True, "message": message}

        season_number = self._extract_season_number(webhook_data)

        return {
            "success": True,
            "message": "Webhook validated successfully",
            "media_block": media_block,
            "media_type": media_type,
            "media_id": media_id,
            "instance_info": instance_info,
            "season_number": season_number,
        }

    def _extract_media_block(
        self, webhook_data: dict
    ) -> Tuple[Optional[dict], Optional[str], Optional[int]]:
        """
        Extract media information from webhook data.

        Args:
            webhook_data: Raw webhook data

        Returns:
            tuple: (media_block, media_type, media_id)
        """
        block = media_block_of(webhook_data)
        if block is None:
            return None, None, None
        return webhook_data[block], block, webhook_data[block].get("id")

    @staticmethod
    def _extract_season_number(webhook_data: dict) -> Optional[int]:
        """
        For a Sonarr Download event (On File Import / Upgrade / Import
        Complete), pull the season number from `episodes[0].seasonNumber` so
        downstream processing can focus the asset match on the correct season
        instead of re-matching the whole show.

        Returns None for movies, series-add events, or payloads without an
        episodes list — callers treat None as "not season-scoped".
        """
        episodes = webhook_data.get("episodes") or []
        if not episodes:
            return None
        season = episodes[0].get("seasonNumber")
        try:
            return int(season) if season is not None else None
        except (TypeError, ValueError):
            return None

    def _find_arr_instance(
        self,
        client_info: Optional[dict] = None,
        media_type: Optional[str] = None,
        instance_name: Optional[str] = None,
        application_url: Optional[str] = None,
    ) -> dict:
        """
        The configured *arr a webhook came from; not found when unclear, since a media id means another item on another *arr.

        Args:
            client_info: Client connection information.
            media_type: ``"series"``, ``"movie"`` or ``"artist"`` from the payload; scopes
                the candidate pool to sonarr / radarr / lidarr respectively. When
                ``None`` (legacy callers) all buckets are searched.
            instance_name: The payload's ``instanceName`` (Sonarr/Radarr's own
                instance name), used only to break a same-IP tie.
            application_url: The payload's ``applicationUrl`` (the arr's own base
                URL, when the user has set it). Carries the listen PORT, so it
                can tell apart same-IP/different-port instances and can identify
                the sender behind a reverse proxy that masks the peer IP.

        Returns:
            dict: Instance lookup result; ``disabled`` when it came from none that is on.
        """
        if not client_info:
            return {"found": False, "error": "No client info provided"}

        peer_host = _normalize_host(client_info.get("client_host"))
        override = (client_info.get("instance_override") or "").strip()

        bucket = _MEDIA_BLOCKS.get(media_type)
        buckets = (bucket,) if bucket else ("radarr", "sonarr", "lidarr")

        instances_config = self.config.instances
        pool = [
            (name, bucket, info)
            for bucket in buckets
            for name, info in getattr(instances_config, bucket, {}).items()
            if info.url
        ]

        # 1) Explicit override, the reliable option behind a reverse proxy — fail closed if it names nothing.
        if override:
            picked = self._match_by_override(pool, override)
            if picked is not None and not picked[2].enabled:
                running = _running_entries(pool, picked)
                if len({_address(c[2].url) for c in running}) == 1:
                    picked = running[0]
            error = f"instance override {override!r} not found"
        else:
            picked, error = self._match_by_sender(
                pool, peer_host, application_url, instance_name
            )
        if picked is None:
            return {"found": False, "error": error}
        name, bucket, info = picked
        if not info.enabled:
            return {"found": False, "error": "sent by none that is on", "disabled": True}
        return {
            "found": True,
            "name": name,
            "type": bucket,
            "api": info.api,
            "url": info.url,
        }

    def _match_by_sender(self, pool, peer_host, application_url, instance_name):
        """Steps 2 on of ``_find_arr_instance``: (the pool entry, which may be turned off, or None; why none)."""
        # An entry that is off for the same app as one that is on doesn't count: the one that is on does.
        pool = [c for c in pool if c[2].enabled or not _running_entries(pool, c)]

        # 2) Peer-IP match (DNS-resolved). Exactly one candidate must match.
        matches = [c for c in pool if _host_matches(c[2].url, peer_host)]
        if len(matches) == 1 and matches[0][2].enabled:
            return matches[0], None

        # 3) One address can stand for several (one host, NAT, a proxy), so the payload tells them apart:
        # applicationUrl first, then the arr's own instanceName.
        group = matches or pool
        on = [c for c in group if c[2].enabled]
        off = [c for c in group if not c[2].enabled]
        picked = self._match_by_application_url(
            group, application_url
        ) or self._disambiguate_by_name(on, instance_name)
        if picked is None and off and self._sent_by_none_of(on, instance_name):
            picked = self._named_elsewhere(pool, application_url, instance_name) or off[0]
        # 4) Exactly one instance of this media type is on → unambiguous target.
        if picked is None and len(on) == 1:
            picked = on[0]
        return picked, "peer IP matched multiple instances" if matches else "No matching instance"

    def _named_elsewhere(self, pool, application_url, instance_name):
        """The instance the payload names at any address, when none that is on fits at the sender's; else None."""
        picked = self._match_by_application_url(pool, application_url)
        default_name = (instance_name or "").strip().lower() in {c[1] for c in pool}
        if picked is not None or default_name:
            return picked
        return self._disambiguate_by_name([c for c in pool if c[2].enabled], instance_name)

    def _sent_by_none_of(self, candidates, instance_name) -> bool:
        """Whether no candidate goes by ``instanceName``; False when one's own name can't be read."""
        sent = (instance_name or "").strip().lower()
        _NAME_CACHE.clear()  # a name read before a rename is no proof of another sender
        names = [
            (self._live_instance_name(c[2].url, c[2].api) or "").strip().lower()
            for c in candidates
        ]
        return not names or bool(sent and all(names) and sent not in names)

    def _match_by_override(self, pool, override):
        """The pool entry that the webhook URL's ``instance`` names, or None."""
        wanted = override.lower()
        for candidate in pool:
            if candidate[0].lower() == wanted:
                return candidate
        # The app may still send the name it had before CHUB renamed it (see shared_names).
        renamed = [
            (name, bucket, info)
            for name, bucket, info in pool
            if renamed_from(name, override, bucket)
            and wanted not in map(str.lower, getattr(self.config.instances, bucket, {}))
        ]
        return renamed[0] if len(renamed) == 1 else None

    def _match_by_application_url(self, candidates, application_url):
        """The one candidate whose URL fits ``applicationUrl`` best, or None; ports and paths agree when both have one."""
        host, port, path = _address(application_url)
        hits = {}
        for cand in candidates:
            c_host, c_port, c_path = _address(cand[2].url)
            if (port and c_port and port != c_port) or (path and c_path and path != c_path):
                continue
            if _host_matches(cand[2].url, host) or _host_matches(application_url, c_host):
                same_path = c_path == path
                rank = (same_path and c_port == port, same_path and bool(path))
                hits.setdefault(rank, []).append(cand)
        best = hits[max(hits)] if hits else []
        return best[0] if len(best) == 1 else None

    def _disambiguate_by_name(self, candidates, instance_name):
        """Pick the one candidate whose name equals the webhook's ``instanceName``.

        Several instances share the connection's peer IP (same host, different
        ports) and the listen port can't be read from the socket, so the arr's
        own instance name is the only automatic signal. Compares against the
        CHUB label first (free) and then each candidate's live ``instanceName``
        (cached). Returns the sole match, or ``None`` when the name is missing,
        matches none, or matches more than one (caller then fails closed).
        """
        target = (instance_name or "").strip().lower()
        if not target:
            return None

        by_label = [c for c in candidates if c[0].strip().lower() == target]
        if len(by_label) == 1:
            return by_label[0]

        by_live = [
            c
            for c in candidates
            if (self._live_instance_name(c[2].url, c[2].api) or "").strip().lower()
            == target
        ]
        return by_live[0] if len(by_live) == 1 else None

    def _live_instance_name(self, url, api):
        """The arr's self-reported ``instanceName``, briefly cached by URL. Only
        successful lookups are cached so a transient outage isn't sticky."""
        if not url or not api:
            return None
        now = time.time()
        cached = _NAME_CACHE.get(url)
        if cached and cached[0] > now:
            return cached[1]
        name = None
        try:
            from backend.util.arr import create_arr_client

            client = create_arr_client(url, api, self.logger)
            if client:
                name = (
                    getattr(client, "instance_name", None) or client.get_instance_name()
                )
                try:
                    client.session.close()
                except Exception:
                    # Best-effort close; a cleanup failure must not mask the
                    # instance name we just looked up.
                    pass
        except Exception:
            name = None
        if name:
            _NAME_CACHE[url] = (now + _NAME_TTL_SECONDS, name)
        return name

    @staticmethod
    def _search(section, errors: list, **by) -> list:
        """A section's search by title, guid or year; a failure goes to errors, not read as no match."""
        try:
            return section.search(**by)
        except Exception as e:
            errors.append(e)
            return []

    @classmethod
    def _candidates(cls, section, errors: list, lookup: _Lookup) -> Iterator[Any]:
        """What the section has for the title, then of its years, as find_live does."""
        yield from cls._search(section, errors, title=lookup.title)
        years = years_in_plex(lookup.year)
        if years:
            yield from cls._search(section, errors, year=list(years))

    @staticmethod
    def _season_episodes(show, season_number) -> list:
        """The show's episodes of one season."""
        seasons = [
            s for s in show.seasons() if int(getattr(s, "index", -1)) == int(season_number)
        ]
        return seasons[0].episodes() if seasons else []

    @classmethod
    def _any_has(cls, items, season_number, errors, has_file) -> bool:
        """True when a film of ``items``, or an episode of a show's season, passes ``has_file``."""
        for item in items:
            try:
                videos = (
                    [item] if season_number is None else cls._season_episodes(item, season_number)
                )
                if any(has_file(video) for video in videos):
                    return True
            except Exception as e:
                errors.append(e)
        return False

    @classmethod
    def _season_present(cls, plex, lookup: _Lookup, season_number: int, errors=None) -> bool:
        """True when Plex has the show and an episode of this season: the season's folder is scanned, not only the show's."""
        errors = [] if errors is None else errors
        for section in plex.library.sections():
            if getattr(section, "type", None) != "show":
                continue
            for show in cls._candidates(section, errors, lookup):
                try:
                    if lookup.is_item(show) and cls._season_episodes(show, season_number):
                        return True
                except Exception as e:
                    errors.append(e)
        return False

    @classmethod
    def _item_present(cls, plex, lookup: _Lookup, errors=None) -> bool:
        """True when a library of its kind has the item. Not by ``recentlyAdded``: a re-import can be old."""
        errors = [] if errors is None else errors
        # A show or a band can have the film's name, and a show its TMDB number.
        kinds = (lookup.kind,) if lookup.kind else ("movie", "show")
        for section in plex.library.sections():
            if getattr(section, "type", None) not in kinds:
                continue
            for item in cls._candidates(section, errors, lookup):
                try:
                    if lookup.is_item(item):
                        return True
                except Exception:
                    continue
        return False

    @classmethod
    def _music_present(cls, plex, lookup: _Lookup, errors: list) -> bool:
        """True when a music library has the artist or album; told by the uploader's index, as Plex and Lidarr give an album different ids."""
        row = {
            "asset_type": lookup.kind,
            "title": lookup.title,
            "parent_title": lookup.artist,
            "musicbrainz_id": (lookup.ids or {}).get("mbid"),
        }
        found = [
            plex_row(item, section, lookup.kind)
            for section in plex.library.sections()
            if getattr(section, "type", None) == "artist"
            for item in cls._search(
                section, errors, title=title_words(lookup.title), libtype=lookup.kind
            )
        ]
        return bool(PlexMediaIndex(found).resolve_row(row)[0])

    @staticmethod
    def _missed_message(label, waited, outcomes) -> str:
        """Why the webhook wait missed the item, from each instance's last check."""
        failed = "; ".join(f"{n}: {e}" for n, e in outcomes.items() if e is not None)
        unreachable = (
            "If Plex is unreachable, check its URL and token in Settings → Instances."
        )
        if all(e is not None for e in outcomes.values()):
            return (
                f"Could not check Plex for {label} through {waited}s of webhook "
                f"delays ({failed}). {unreachable}"
            )
        slow = (
            f"{label} not found in Plex after {waited}s of webhook delays. "
            "If Plex scans take longer, raise 'Webhook max retries' or "
            "'Webhook retry delay' in Settings → General."
        )
        return f"{slow} Could not check {failed}. {unreachable}" if failed else slow

    @classmethod
    def _found(cls, plex, lookups, season_number, errors, has_file=None) -> bool:
        """True when any lookup finds the item, its season, or, given ``has_file``, a video that passes it, in this Plex."""
        if has_file:
            return cls._file_present(plex, lookups, season_number, errors, has_file)
        if lookups[0].kind in MUSIC_SOURCES:
            return any(cls._music_present(plex, lookup, errors) for lookup in lookups)
        return any(
            cls._season_present(plex, lookup, season_number, errors)
            if season_number is not None
            else cls._item_present(plex, lookup, errors)
            for lookup in {lookup[:2]: lookup for lookup in lookups}.values()
        )

    @classmethod
    def _file_present(cls, plex, lookups, season_number, errors, has_file) -> bool:
        """True when a film, or an episode of the season, that a lookup finds passes ``has_file``."""
        kind = "movie" if season_number is None else "show"
        guids = [lookup.guid for lookup in lookups if lookup.guid]
        for section in plex.library.sections():
            if getattr(section, "type", None) != kind:
                continue
            for lookup in {lookup.title: lookup for lookup in lookups}.values():
                found = cls._candidates(section, errors, lookup)
                items = (item for item in found if lookup.is_named(item))
                if cls._any_has(items, season_number, errors, has_file):
                    return True
            for guid in dict.fromkeys(guids):
                items = cls._search(section, errors, guid=guid)
                if cls._any_has(items, season_number, errors, has_file):
                    return True
        return False

    @classmethod
    def _search_server(cls, plex_server, target, lookups, season_number, new_file=None):
        """(found, why the check could not finish: None when every search answered) for one of _plex_targets."""
        name, url, token = target
        has_file = partial(new_file.is_in, server=name) if new_file else None
        errors = []
        try:
            plex = plex_server(url, token, timeout=10)
            if cls._found(plex, lookups, season_number, errors, has_file):
                return True, None
        except Exception as e:
            errors.append(e)
        return False, errors[-1] if errors else None

    def _plex_targets(self, only: Optional[Iterable[str]] = None) -> List[Tuple[str, str, str]]:
        """(name, url, token) of each Plex server that is on and safe to call, of ``only`` when given."""
        from backend.util.ssrf_guard import is_safe_url

        targets = []
        for name, details in getattr(self.config.instances, "plex", {}).items():
            if not details.enabled or (only is not None and name not in only):
                continue
            url, token = details.url, details.api
            if not url or not token:
                continue
            safe, reason = is_safe_url(url)
            if not safe:
                log = self.logger.get_adapter("WEBHOOK")
                log.warning(f"Refused Plex lookup for instance {name}: {reason}")
                continue
            targets.append((name, url, token))
        return targets

    def servers_behind(
        self, media_title: str, year, season_number, plex_matches, servers=None, new_file=None, ids=None, kind=None, artist=None
    ) -> List[str]:
        """Of two or more ``servers``, those not seen to have the item, its season, or ``new_file`` when given."""
        targets = self._plex_targets(servers)
        if len(targets) < 2:
            return []
        from plexapi.server import PlexServer

        lookups = _lookups(media_title, year, plex_matches, ids, kind, artist)
        return [
            target[0]
            for target in targets
            if not self._search_server(PlexServer, target, lookups, season_number, new_file)[0]
        ]

    def wait_for_plex_availability(
        self,
        media_title: str,
        year=None,
        season_number=None,
        is_added_event=False,
        plex_matches: Iterable[Tuple[str, Optional[int], Optional[str]]] = (),
        new_file: Optional[ImportedFile] = None,
        servers: Optional[Iterable[str]] = None,
        ids: Optional[Dict[str, Optional[str]]] = None,
        kind: Optional[str] = None,
        artist: Optional[str] = None,
    ) -> bool:
        """Whether Plex (one of ``servers``, else any) lists the item, its season, or ``new_file`` when given; an import waits for Plex's scan, an added event never."""
        log = self.logger.get_adapter("WEBHOOK")

        try:
            from plexapi.server import PlexServer

            targets = self._plex_targets(servers)
            if not targets:
                return True  # Nothing checkable — don't block.

            lookups = _lookups(media_title, year, plex_matches, ids, kind, artist)

            outcomes = {}  # each instance's last check: None, or why it failed

            def _present() -> bool:
                # One pass across every instance; True on the first hit. Sharing a
                # single budget (vs a retry loop nested per instance) keeps M
                # instances from multiplying the wait to M × retries × delay.
                for target in targets:
                    found, error = self._search_server(
                        PlexServer, target, lookups, season_number, new_file
                    )
                    if found:
                        return True
                    outcomes[target[0]] = error
                    if error is not None:
                        log.debug(f"Plex check failed for {target[0]}: {error}")
                return False

            label = (
                f"'{media_title}' Season {season_number}"
                if season_number is not None
                else f"'{media_title}'"
            ) + (" (new copy)" if new_file else "")

            # Already in Plex → no wait at all.
            if _present():
                log.info(f"Found {label} in Plex")
                return True

            # A pre-download add produces no new scan; don't wait for one.
            if is_added_event:
                log.debug(f"{label} not in Plex — not waiting")
                return False

            # Genuinely new import Plex hasn't scanned yet: wait, then retry.
            if self.initial_delay > 0:
                log.debug(f"Waiting {self.initial_delay}s for Plex to scan new media")
                time.sleep(self.initial_delay)

            for attempt in range(self.max_retries + 1):
                if _present():
                    log.info(f"Found {label} in Plex")
                    return True
                if attempt < self.max_retries:
                    log.debug(
                        f"Not found in Plex yet, retrying in {self.retry_delay}s "
                        f"(attempt {attempt + 1}/{self.max_retries})"
                    )
                    time.sleep(self.retry_delay)

            waited = self.initial_delay + self.max_retries * self.retry_delay
            log.warning(self._missed_message(label, waited, outcomes))
            return False

        except ImportError:
            log.debug("plexapi not available, skipping Plex availability check")
            return True
        except Exception as e:
            log.error(f"Error checking Plex availability: {e}")
            return True  # Don't block processing on Plex check failure
