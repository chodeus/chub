"""Sort params Radarr/Sonarr accept on /wanted/missing and /wanted/cutoff.

Both bind ``sortDirection`` to an enum (``ascending``/``descending``) and reject
anything else with a 400, which aborted the Upgradinatorr profile. ``sortKey``
is checked against a per-endpoint allow-list; an unknown key is silently
replaced by the endpoint's default, so the requested order never applied.
"""

import pytest

from backend.util.arr import RadarrClient, SonarrClient

# The keys each app's Wanted controllers allow (MissingController.cs /
# CutoffController.cs in Radarr.Api.V3 and Sonarr.Api.V3).
RADARR_SORT_KEYS = {
    "movieMetadata.digitalRelease",
    "movieMetadata.inCinemas",
    "movieMetadata.physicalRelease",
    "movieMetadata.sortTitle",
    "movieMetadata.year",
    "movies.lastSearchTime",
}
SONARR_SORT_KEYS = {
    "episodes.airDateUtc",
    "episodes.lastSearchTime",
    "series.sortTitle",
}


def _client(cls):
    client = cls.__new__(cls)
    client.url = "http://arr.test"
    client.requests = []

    def fake_get(endpoint, headers=None, params=None):
        client.requests.append((endpoint, params))
        return {"records": [], "totalRecords": 0}

    client.make_get_request = fake_get
    client.make_get_request_threadsafe = fake_get
    return client


@pytest.mark.parametrize("threadsafe", [False, True])
@pytest.mark.parametrize("wanted", ["missing", "cutoff"])
@pytest.mark.parametrize(
    "cls, allowed_keys, expected_key",
    [
        (RadarrClient, RADARR_SORT_KEYS, "movieMetadata.digitalRelease"),
        (SonarrClient, SONARR_SORT_KEYS, "episodes.airDateUtc"),
    ],
)
def test_wanted_requests_send_sort_params_the_arr_accepts(
    cls, allowed_keys, expected_key, wanted, threadsafe
):
    client = _client(cls)

    getattr(client, f"get_wanted_{wanted}")(page=2, page_size=50, threadsafe=threadsafe)

    [(endpoint, params)] = client.requests
    assert endpoint == f"http://arr.test/api/v3/wanted/{wanted}"
    assert params["page"] == 2
    assert params["pageSize"] == 50
    assert params["sortDirection"] == "descending"
    assert params["sortKey"] == expected_key
    assert params["sortKey"] in allowed_keys
