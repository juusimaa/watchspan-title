# watchspan-title

A list of films and TV shows, rebuilt from [Wikidata](https://www.wikidata.org) every
Monday, for title search in the Watchspan app.

The newest list is described in
[`manifest.json`](https://github.com/juusimaa/watchspan-title/releases/latest/download/manifest.json).
It is a SQLite database with a full-text index, compressed with xz.

## What is in it

- Films on at least 3 Wikimedia sites, all Finnish films, and films of the last two years.
  Music videos, video albums, adverts and films that were never made are left out.
- Shows that have a TVmaze ID in Wikidata. Nothing is read from TVmaze.
- English, Finnish and original titles, year, length of films, TVmaze ID, and the number of
  Wikimedia sites as a measure of how well known the title is.

A length or year that Wikidata doesn't have is left empty. If it has several lengths within
15% of each other, the shortest is used; if they differ more, none is.

## Running it

Python 3.11 or newer, nothing to install:

    python3 -m unittest
    python3 build_titles.py out --url-prefix https://example.org

Nothing is published if an answer from Wikidata is cut off, a title in `known_titles.json`
is missing or wrong, or a count falls more than 10% below `stats.json`. If a real change
causes that, run the workflow by hand with "Publish even if the list is over 10% smaller".

`folding-cases.json` is shared with the app, which must split titles into words the same way.
A new database format needs a new manifest name, so that older versions of the app keep working.

## Support and privacy pages

`docs` holds the Watchspan app's [support page](https://juusimaa.github.io/watchspan-title/support)
and [privacy policy](https://juusimaa.github.io/watchspan-title/privacy), published with GitHub Pages.

## Licence

The code is [MIT](LICENSE). The title data comes from Wikidata and is
[CC0](https://creativecommons.org/publicdomain/zero/1.0/).
