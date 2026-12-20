import pytest

from musikrecommandation.recommend import (
    Album, Library, OwnedAlbum, discoveries, familiar_candidates, new_release_candidates,
    normalise_artist, normalise_title, normalise_track, pick_albums, played_candidates,
    rank_similar_artists, recommended_song_candidates,
)


def album(mbid, title="Title", artist="Artist", kind="Album", secondary=()):
    return Album(mbid, title, artist, "2000", kind, secondary)


@pytest.mark.parametrize("variant", [
    "Homogenic (Deluxe Edition)", "Homogenic [Remastered]", "homogenic",
    "Homogenic - 2011 Remaster", "Homogenic (20th Anniversary Edition) [Remastered]",
    "Homogenic 25th Anniversary Edition", "Homogenic Deluxe Edition", "Homogenic (Legacy Edition)",
    "Homogenic (Hi-Res Version)", "Homogenic [Disc 1]", "Homogenic CD 2",
])
def test_editions_match(variant):
    assert normalise_title(variant) == normalise_title("Homogenic")


@pytest.mark.parametrize("one, other", [
    ("1989 (Taylor's Version)", "1989"), ("( )", "[ ]"), ("Weezer (Blue)", "Weezer"),
    ("Remastered", "Deluxe"), ("IV", "V"), ("夜", "朝"),
    ("Falco 3", "Falco"), ("Special Edition", "Special"), ("Album Version", "Album"),
])
def test_different_albums_stay_different(one, other):
    assert normalise_title(one) != normalise_title(other)


def test_artist_spelling():
    assert normalise_artist("The Beatles") == normalise_artist("Beatles")
    assert normalise_artist("Björk") == normalise_artist("bjork")
    assert normalise_artist("Simon & Garfunkel") == normalise_artist("Simon and Garfunkel")


def test_umlaut_spellings():
    assert normalise_title("Görlitzer Park") == normalise_title("Goerlitzer Park")
    assert normalise_title("Görlitzer Park") == normalise_title("Gorlitzer Park")
    assert normalise_artist("MØ") == normalise_artist("Mo")


def test_library_matches_by_id_or_name():
    library = Library([
        OwnedAlbum("Wrong tags", ("X",), "AB"), OwnedAlbum("Dummy (Deluxe)", ("Portishead",)),
    ])
    assert library.has(album("ab"))
    assert library.has(album("other", "Dummy", "Portishead"))
    assert not library.has(album("other", "Dummy", "Someone Else"))


def test_guests_in_track_titles_are_ignored():
    for variant in ("Telephone (With Beyonce)", "Telephone [feat. Beyoncé]", "Telephone ft. Beyoncé"):
        assert normalise_track(variant) == normalise_track("Telephone")
    assert normalise_track("Telephone (Live)") != normalise_track("Telephone")
    assert normalise_track("With or Without You") != normalise_track("With")


def test_library_finds_albums_inside_other_albums():
    songs = [f"Song {n}" for n in range(10)]
    versions = {
        "whole": [["Unknown"], songs], "regional": [[*songs[:9], "Again Again"]],
        "partly": [[*songs[:8], "Else", "More"]], "unknown": [], "empty": [[]],
    }
    asked = []

    def tracklists(wanted):
        asked.append(wanted.artist)
        return versions[wanted.mbid]

    monster = OwnedAlbum("The Fame Monster", ("Lady Gaga",), id="1")
    library = Library([monster], lambda owned: ["Bad Romance", *songs], tracklists)
    found = [mbid for mbid in versions if library.has(album(mbid, "The Fame", "Lady Gaga"))]
    assert found == ["whole", "regional"]
    # Nothing is looked up for artists that are not in the library.
    assert not library.has(album("whole", "The Fame", "Someone Else"))
    assert set(asked) == {"Lady Gaga"}


def lookup_in(details):
    return lambda mbids: {mbid: details[mbid] for mbid in mbids if mbid in details}


def test_played_albums_are_filtered_and_sorted():
    played = [
        {"release_group_mbid": "few", "listen_count": 1},
        {"release_group_mbid": "many", "listen_count": 9},
        {"release_group_mbid": "owned", "listen_count": 50},
        {"release_group_mbid": "single", "listen_count": 60},
        {"release_group_mbid": "live", "listen_count": 70},
        {"release_group_name": "unmapped", "listen_count": 80},
    ]
    details = {
        "few": album("few", "Few"), "many": album("many", "Many"), "owned": album("owned", "Owned"),
        "single": album("single", "Single", kind="Single"),
        "live": album("live", "Live", secondary=("Live",)),
    }
    library = Library([OwnedAlbum("Owned", ("Artist",))])
    picks = pick_albums(played_candidates(played), lookup_in(details), library, set(), 10)
    assert [(p.album.mbid, p.reason) for p in picks] == [("many", "9 listens"), ("few", "1 listen")]


def test_pick_stops_looking_up_when_the_list_is_full():
    asked = []

    def lookup(mbids):
        asked.append(len(mbids))
        return {mbid: album(mbid, mbid) for mbid in mbids}

    candidates = [(f"rg{n}", "") for n in range(120)]
    assert len(pick_albums(candidates, lookup, Library([]), set(), 3)) == 3
    assert asked == [50]
    assert len(pick_albums(candidates, lookup, Library([]), set(), 110)) == 110
    assert asked == [50, 50, 50, 20]


def test_pick_skips_and_never_repeats():
    details = {mbid: album(mbid, mbid) for mbid in "abc"}
    candidates = [("a", "1"), ("b", "2"), ("b", "3"), ("c", "4"), ("unknown", "5")]
    picks = pick_albums(candidates, lookup_in(details), Library([]), {"a"}, 10)
    assert [(p.album.mbid, p.reason) for p in picks] == [("b", "2"), ("c", "4")]


def test_familiar_artists_take_turns():
    artists = [
        {"artist_mbid": "x", "artist_name": "X", "listen_count": 5},
        {"artist_mbid": "y", "artist_name": "Y", "listen_count": 1},
        {"artist_mbid": "z", "artist_name": "Z", "listen_count": 1},
    ]
    found = familiar_candidates(artists, {"x": ["x1", "x2", "x3"], "y": ["y1"]})
    assert [mbid for mbid, _ in found] == ["x1", "y1", "x2", "x3"]
    assert [reason for _, reason in found[:2]] == ["you play X (5 listens)", "you play Y (1 listen)"]


def test_new_releases_start_with_the_favourite_artists():
    def release(mbid, confidence, kind="Album", secondary=None):
        return {"release_group_mbid": mbid, "release_group_primary_type": kind,
                "release_group_secondary_type": secondary,
                "release_date": "2026-12-01", "confidence": confidence}

    releases = [release("rare", 1), release("often", 90), release("single", 99, "Single"),
                release("live", 99, secondary="Live"), release(None, 5)]
    assert new_release_candidates(releases) == [
        ("often", "released 2026-12-01"), ("rare", "released 2026-12-01")]


def test_recommended_songs_are_grouped_by_album():
    scores = {"s1": 0.9, "s2": 0.5, "s3": 0.6, "unmapped": 1}
    assert recommended_song_candidates(scores, {"s1": "a", "s2": "b", "s3": "b"}) == [
        ("b", "has 2 songs recommended to you"), ("a", "has 1 song recommended to you")]


def test_similar_artists_are_weighted_by_the_square_root_of_listens():
    seeds = [
        {"artist_mbid": "a", "artist_name": "A", "listen_count": 900},
        {"artist_mbid": "b", "artist_name": "B", "listen_count": 100},
    ]
    similar = {
        "a": [{"artist_mbid": "x", "name": "X", "score": 1000},
              {"artist_mbid": "b", "name": "B", "score": 900},
              {"artist_mbid": "y", "name": "Y", "score": 500}],
        "b": [{"artist_mbid": "y", "name": "Y", "score": 4}],
    }
    ranked = rank_similar_artists(seeds, similar, {"a", "b"})
    assert [(r.name, round(r.score, 3)) for r in ranked] == [("X", 0.75), ("Y", 0.625)]
    assert ranked[1].because_of == ("A", "B")


def test_discoveries_take_first_suitable_album_per_artist():
    seeds = [{"artist_mbid": "a", "artist_name": "A", "listen_count": 1}]
    artists = rank_similar_artists(seeds, {"a": [
        {"artist_mbid": "x", "name": "X", "score": 2}, {"artist_mbid": "y", "name": "Y", "score": 1},
    ]}, {"a"})
    names = ["single", "owned", "played", "good", "later"]
    details = {n: album(n, n, "X", "Single" if n == "single" else "Album") for n in names}
    library = Library([OwnedAlbum("owned", ("X",))])
    picks = discoveries(artists, {"x": names, "y": ["unknown"]}, details, library, {"played"}, 10)
    assert [(p.album.mbid, p.reason) for p in picks] == [("good", "similar to A")]
