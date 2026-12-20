import pytest

from musikrecommandation.recommend import (
    Album, Library, OwnedAlbum, discoveries, normalise_artist, normalise_title, normalise_track,
    played_not_owned, rank_similar_artists,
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


def test_played_not_owned_filters_and_sorts():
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
    picks = played_not_owned(played, details, Library([OwnedAlbum("Owned", ("Artist",))]), 10)
    assert [(p.album.mbid, p.reason) for p in picks] == [("many", "9 listens"), ("few", "1 listen")]
    assert len(played_not_owned(played, details, Library([]), 1)) == 1


def test_similar_artists_are_weighted_by_listens():
    seeds = [
        {"artist_mbid": "a", "artist_name": "A", "listen_count": 75},
        {"artist_mbid": "b", "artist_name": "B", "listen_count": 25},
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
