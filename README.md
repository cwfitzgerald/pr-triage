# pr-triage

A local database of the open pull requests of GitHub repositories, with a table UI.
See `DESIGN.md` for the data model, the commands and the HTTP API.

## Run

You need [uv](https://docs.astral.sh/uv/) and a GitHub token. The token comes from `GH_TOKEN`,
then `GITHUB_TOKEN`, then `gh auth token`.

```sh
uv run triage sync            # read all repositories in triage.toml from GitHub
uv run triage serve           # start the UI at http://127.0.0.1:8765
```

`triage.toml` holds the repositories and the path rules. The database is `var/triage.db`.
`uv run triage --help` lists the commands.

## License

MIT, Apache-2.0 or Zlib, at your option. See `LICENSE.MIT`, `LICENSE.APACHE` and `LICENSE.ZLIB`.
The files in `web/vendor/` have their own licenses; see `web/vendor/README.md`.
