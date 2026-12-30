# Changelog

## 0.6.4 (2026-12-30)

- Bundle the existing Plex Recently Added icons in both sizes and list the
  integration under TV & streaming in Home Assistant.
- Update the GitHub Actions used for validation and testing. Publish the
  HACS release ZIP with the GitHub CLI.

Sensor behavior and configuration are unchanged from 0.6.3.

## 0.6.3 (2026-12-29)

Based on [upstream 0.6.2](https://github.com/custom-components/sensor.plex_recently_added/releases/tag/0.6.2).

- Restore cached media and register sensors before making network requests.
  Run one initial refresh in the background. Validate new connections separately.
- Select the newest items per type across libraries before fetching metadata.
  Reuse one lookup per type and normalized title, including across TV episodes.
- Reuse Home Assistant HTTP connections. Limit concurrent TMDB requests to
  four across entries and limit concurrent Plex library requests to four per entry.
- Save a private per-entry snapshot and time-limited metadata. Refresh Plex
  every ten minutes, including when TMDB is unavailable.
- Set explicit request deadlines, isolate library and metadata failures and
  preserve previous results during outages. Keep credentials out of artwork URLs.
- Add debug timings for setup, cache, library discovery, retrieval, selection
  and metadata requests.
- Preserve the original domain, entity identities, per-type and combined data,
  card attributes, signed artwork routes, deep links, configuration and options.
