# musikrecommandation

Recommends albums to buy from your recent ListenBrainz listening and leaves out
everything that is already in Jellyfin. It prints five lists:

- **You play these but don't own them**: your most played albums missing from Jellyfin
- **New releases**: albums of the last 90 days by artists you listen to, starting with
  those you play most
- **More from your artists**: popular albums you have not played by your top 25 artists
- **Picked by ListenBrainz**: albums with songs that ListenBrainz recommends to you,
  based on people with similar taste
- **New discoveries**: popular albums by artists similar to your top 25 artists

An album only appears in the first list that picks it.

## Setup

```sh
cp config.example.toml config.toml
chmod 600 config.toml
```

Fill in `config.toml`. MetaBrainz requires a contact (email or website) from every
API client, so the script does not run without one.

## Usage

```sh
uv run musikrecommandation
```

This opens a small menu for the listening period, the number of albums, the cache and
the output file. Choose with the arrow keys, start with Enter, quit with Esc.

With any option on the command line, the menu is skipped, for example in scripts:

```sh
uv run musikrecommandation --range year --limit 20 --output shopping.md
```

The result is also saved to `recommendations.md` unless you choose another file. The
file is overwritten on every run.
Albums you ticked there stay ticked as long as they are still recommended.
The first run takes a few minutes because MetaBrainz allows one request per second.

### Rejecting albums

Change `[ ]` to `[-]` in the result to never see an album again. The next run remembers
it in `~/.local/share/musikrecommandation/rejected.md` and fills its place with another
one. To undo this, delete its line there.

## Cache

To keep the load on MetaBrainz low, answers are kept in
`~/.cache/musikrecommandation/` and later runs only fetch what is missing:

- similar artists, album details, track lists and the albums of recommended songs: 30 days
- popular albums of an artist: 14 days, so brand-new albums can show up late

Your listening statistics, new releases, recommended songs and your Jellyfin library
are always read fresh. If ListenBrainz does not answer, the script uses its last answer
about you, kept for up to 90 days, and tells you how old it is. Use `--refresh` to fetch everything again. The folder can be
deleted at any time; rejected albums are stored elsewhere and are kept.

## Good to know

- An album counts as owned if its MusicBrainz release group ID matches, or if artist
  and title match. Edition suffixes such as "(Deluxe Edition)",
  disc numbers and umlaut spellings (ö/oe) are ignored. If an artist
  has several albums with the same title, owning one hides the others.
- An album also counts as owned if one of your albums by the same artist contains at
  least 90% of its tracks. For example, the two-disc edition of "The Fame Monster"
  includes "The Fame".
- Singles, live albums, compilations, remixes and bootlegs are left out, and so are
  albums that ListenBrainz could not link to MusicBrainz.
- ListenBrainz sometimes answers scripts with a "Verifying your browser" page, mostly
  for data about you. The script then uses the last answer it got. It only stops if there
  is none yet, for example the first time you choose a listening period. Try again later.
- If MusicBrainz is down or busy, album details come from ListenBrainz instead. It does
  not know which albums are live, compilations, bootlegs or part of another album you
  own, so some of these may show up. The script warns you when that happens.
- If the new releases or the recommended songs cannot be read and there is no earlier
  answer, that list stays empty and the script continues with a warning.

## Tests

```sh
uv run pytest
```

## License

[MIT](LICENSE)
