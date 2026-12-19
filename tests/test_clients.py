import json

import pytest
import requests

import musikrecommandation as app
from musikrecommandation.clients import ApiError, Http, Jellyfin, ListenBrainz


def reply(body=None, status=200, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    response.encoding = "utf-8"
    response.headers.update(headers or {})
    return response


class FakeSession:
    """Answers with queued replies, or through a function of (url, params)."""

    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params or {}, headers))
        return self.replies(url, params or {}) if callable(self.replies) else self.replies.pop(0)


def make_http(replies, slept=None):
    return Http("test/1 ( me )", FakeSession(replies), (slept if slept is not None else []).append, lambda: 0)


def test_browser_check_is_reported_and_not_retried():
    http = make_http([reply("<!DOCTYPE html><title>Verifying your browser</title>")])
    with pytest.raises(ApiError, match="browser verification"):
        ListenBrainz(http, "me", "secret").top_artists("month")
    assert len(http.session.calls) == 1


def test_missing_statistics_suggest_another_range():
    with pytest.raises(ApiError, match="--range year"):
        ListenBrainz(make_http([reply("", 204)]), "me", "secret").top_artists("month")


def test_rate_limit_waits_and_retries():
    slept = []
    http = make_http([reply({}, 429, {"X-RateLimit-Reset-In": "7"}), reply({"ok": 1})], slept)
    assert http.get("https://example.org") == {"ok": 1}
    assert slept == [7]


def test_waits_grow_when_the_server_stays_busy():
    slept = []
    busy = [reply({}, 503, {"Retry-After": "1"}) for _ in range(3)]
    assert make_http([*busy, reply({"ok": 1})], slept).get("https://example.org") == {"ok": 1}
    assert slept == [2, 4, 8]


def test_rate_limit_gives_up():
    with pytest.raises(ApiError, match="429"):
        make_http([reply({}, 429)] * 4).get("https://example.org")


def test_requests_to_one_host_are_spaced():
    slept = []
    http = make_http(lambda url, params: reply({}), slept)
    for url in ("https://a.org/1", "https://b.org/1", "https://a.org/2"):
        http.get(url, interval=1)
    assert slept == [1]


def test_error_does_not_contain_the_token():
    with pytest.raises(ApiError) as error:
        ListenBrainz(make_http([reply({}, 401)]), "me", "secret").top_artists("month")
    assert "secret" not in str(error.value)


def test_jellyfin_reads_all_pages():
    items = [{"Name": f"Album {n}", "AlbumArtist": "A"} for n in range(3)]
    items[0]["ProviderIds"] = {"MusicBrainzReleaseGroup": "rg"}
    http = make_http([
        reply({"Items": items[:2], "TotalRecordCount": 3}),
        reply({"Items": items[2:], "TotalRecordCount": 3}),
    ])
    albums = Jellyfin(http, "http://jelly/", "key").albums()
    assert [a.title for a in albums] == ["Album 0", "Album 1", "Album 2"]
    assert albums[0].mbid == "rg"
    assert [params["StartIndex"] for _, params, _ in http.session.calls] == [0, 2]


def test_config_names_missing_settings(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[listenbrainz]\nusername = "me"\ntoken = " "\n[jellyfin]\nurl = "x"\napi_key = "y"\n')
    with pytest.raises(app.ConfigError) as error:
        app.load_config(path)
    assert "[listenbrainz] token" in str(error.value)
    assert "[musicbrainz] contact" in str(error.value)
    assert "username" not in str(error.value)


def test_whole_run(tmp_path, monkeypatch, capsys):
    def group(mbid, title, artist):
        return {"id": mbid, "title": title, "primary-type": "Album", "first-release-date": "1999-01-01",
                "artist-credit": [{"name": artist}]}

    def server(url, params):
        if url == "http://jelly/Items":
            return reply({"Items": [{"Name": "Have It", "AlbumArtist": "Fav"}], "TotalRecordCount": 1})
        if url.endswith("/stats/user/me/artists"):
            return reply({"payload": {"artists": [{"artist_mbid": "fav", "artist_name": "Fav", "listen_count": 9}]}})
        if url.endswith("/stats/user/me/release-groups"):
            return reply({"payload": {"release_groups": [
                {"release_group_mbid": "have", "listen_count": 6}, {"release_group_mbid": "want", "listen_count": 3}]}})
        if "similar-artists" in url:
            return reply([{"artist_mbid": "new", "name": "New", "score": 5}])
        if url.endswith("/top-release-groups-for-artist/new"):
            return reply([{"release_group_mbid": "minor", "total_listen_count": 1},
                          {"release_group_mbid": "hit", "total_listen_count": 8}])
        assert url == "https://musicbrainz.org/ws/2/release-group"
        return reply({"release-groups": [
            group("have", "Have It", "Fav"), group("want", "Want [It]", "Fav"),
            group("minor", "Minor", "New"), group("hit", "Hit", "New")]})

    session = FakeSession(server)
    monkeypatch.setattr(app, "Http", lambda agent: Http(agent, session, lambda seconds: None))
    config = tmp_path / "config.toml"
    config.write_text(
        '[listenbrainz]\nusername = "me"\ntoken = "lbtoken"\n'
        '[jellyfin]\nurl = "http://jelly"\napi_key = "jfkey"\n[musicbrainz]\ncontact = "me@example.org"\n')
    output = tmp_path / "out.md"
    app.main(["--config", str(config), "--output", str(output)])

    printed = capsys.readouterr().out
    assert "Fav - Want [It] (1999)\n    3 listens" in printed
    assert "New - Hit (1999)\n    similar to Fav" in printed
    assert "Have It" not in printed and "Minor" not in printed
    markdown = output.read_text()
    assert "- [ ] **Fav** - [Want \\[It\\]](https://musicbrainz.org/release-group/want) (1999): 3 listens" in markdown
    assert "Hit" in markdown and "Have It" not in markdown

    for url, _, headers in session.calls:
        assert headers["User-Agent"] == "musikrecommandation/0.1.0 ( me@example.org )"
        auth = headers.get("Authorization", "")
        assert ("lbtoken" in auth) == url.startswith("https://api.listenbrainz.org/")
        assert ("jfkey" in auth) == url.startswith("http://jelly/")
