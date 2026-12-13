# Contributing to MyDocBot

Thanks for helping out. Bug reports, fixes and ideas are welcome.

## Set up

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

## Before you open a pull request

Run the gate and make sure it passes:

```bash
bash lint.sh    # ruff, then mypy, then pytest
```

## Branches

Branch from `dev` and open your pull request against `dev`. `main` is the
latest release and is only updated at release time.

## Tests

Tests stay mocked: the Google API is faked and every data path points into a
temporary directory. They must never touch real data files such as
`docs_config.json`, `token.json` or `credentials.json`. The autouse
`_isolate_data_dir` fixture in `tests/conftest.py` does this for you; rely on
it and the `tmp_*_path` fixtures there, and do not bypass them.

## Changelog

For any user-facing change, add an entry under `[Unreleased]` in
[`CHANGELOG.md`](CHANGELOG.md), most recent first.

## Privacy

Never paste doc IDs, note contents, `token.json` or `credentials.json` into
issues, pull requests or commits. To report a security problem, follow
[`SECURITY.md`](SECURITY.md) instead of opening an issue.
