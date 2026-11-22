import asyncio
from datetime import date

import httpx
import pytest
import respx

from recsys.ingest import TMDB_API, TMDBClient, parse_details, pick_trailer, slugify

DETAILS = {
    "id": 603,
    "title": "The Matrix",
    "overview": "A hacker learns the truth.",
    "release_date": "1999-03-30",
    "runtime": 136,
    "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
    "vote_average": 8.2,
    "popularity": 80.5,
    "poster_path": "/p.jpg",
    "backdrop_path": "/b.jpg",
    "credits": {
        "cast": [{"id": i, "name": f"Actor {i}", "popularity": i} for i in range(1, 8)],
        "crew": [{"job": "Writer", "name": "W"}, {"job": "Director", "name": "Lana Wachowski"}],
    },
    "videos": {
        "results": [
            {"site": "YouTube", "type": "Teaser", "key": "teaser"},
            {"site": "YouTube", "type": "Trailer", "key": "unofficial"},
            {"site": "YouTube", "type": "Trailer", "key": "official", "official": True},
        ]
    },
}


def test_parse_details_matches_the_legacy_fields():
    record = parse_details(DETAILS)
    assert record.release_date == date(1999, 3, 30)
    assert record.director == "Lana Wachowski"
    assert record.genres == ["Action", "Science Fiction"]
    assert len(record.cast) == 5
    assert record.video_url == "https://www.youtube.com/embed/official"
    assert record.slug == "the-matrix-1999"
    assert record.rich_text == (
        "Title: The Matrix (1999). Genres: Action, Science Fiction. "
        "Actors: Actor 1, Actor 2, Actor 3, Actor 4, Actor 5. Director: Lana Wachowski. "
        "Overview: A hacker learns the truth.."
    )


def test_parse_details_handles_missing_data():
    record = parse_details({"id": 1, "title": "Untitled", "release_date": ""})
    assert record.release_date is None
    assert record.director is None
    assert record.video_url is None
    assert record.slug == "untitled"


def test_trailer_falls_back_to_first_youtube_trailer():
    assert pick_trailer([{"site": "YouTube", "type": "Trailer", "key": "a"}]).endswith("/a")
    assert pick_trailer([{"site": "Vimeo", "type": "Trailer", "key": "a"}]) is None


def test_slugify_strips_accents_and_symbols():
    assert slugify("Amélie: El Fabuloso Destino!") == "amelie-el-fabuloso-destino"


@respx.mock
def test_tmdb_client_retries_rate_limits():
    route = respx.get(f"{TMDB_API}/movie/603").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=DETAILS),
        ]
    )

    async def call():
        async with httpx.AsyncClient() as http:
            return await TMDBClient(http, "key").get_json("/movie/603")

    assert asyncio.run(call())["id"] == 603
    assert route.call_count == 2


@respx.mock
def test_tmdb_client_limits_concurrency():
    active = 0
    peak = 0

    async def slow(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(200, json={})

    respx.get(url__startswith=f"{TMDB_API}/movie/").mock(side_effect=slow)

    async def call():
        async with httpx.AsyncClient() as http:
            client = TMDBClient(http, "key", max_concurrency=3)
            await asyncio.gather(*(client.get_json(f"/movie/{i}") for i in range(12)))

    asyncio.run(call())
    assert peak == 3


@pytest.mark.parametrize("status", [404, 500])
@respx.mock
def test_tmdb_client_raises_other_errors(status):
    respx.get(f"{TMDB_API}/movie/1").mock(return_value=httpx.Response(status))

    async def call():
        async with httpx.AsyncClient() as http:
            await TMDBClient(http, "key").get_json("/movie/1")

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(call())
