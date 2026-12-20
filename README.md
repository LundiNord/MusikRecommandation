# musikrecommandation

Recommends albums to buy from your recent ListenBrainz listening and leaves out
everything that is already in Jellyfin. It prints two lists:

- **You play these but don't own them**: your most played albums missing from Jellyfin
- **New discoveries**: popular albums by artists similar to your top artists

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
The first run takes around a minute because MetaBrainz allows one request per second.

## Cache

To keep the load on MetaBrainz low, answers are kept in
`~/.cache/musikrecommandation/` and later runs only fetch what is missing:

- similar artists, album details and track lists: 30 days
- popular albums of an artist: 14 days, so brand-new albums can show up late

Your listening statistics and your Jellyfin library are always read fresh. Use
`--refresh` to fetch everything again. The folder can be deleted at any time.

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
- ListenBrainz sometimes answers scripts with a "Verifying your browser" page. The
  script then stops with a message. Try again later.

## Tests

```sh
uv run pytest
```

## License

[MIT](LICENSE)
