# Publishing Gateway

To run install poetry and execute:

    cp publishing_gw/config.py{.template,}

    poetry run publishing_gw

## Example usage

Regarding the different authorization options see [SSO](docs/SSO.md), e.g. with a JWT as Bearer token:

```sh
curl -i -X PUT -H "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJodHRwczovL3Nzby5jM3ZvYy5kZS8iLCJzdWIiOiJ2aXJpQGMzdm9jLmRlIiwiYXVkIjoicHVibGlzaGluZy1ndyIsIm5pY2tuYW1lIjoidmlyaSIsImdyb3VwcyI6WyJwdWJsaXNoaW5nX2RlbW9jb24iXX0.MBBX_aPSF4iiEuiqah6HeMj7WGPgHgfAyS7qpaOSNEY" -F 'meta={
    "recording":{
      "language":"deu",
      "mime_type": "text/vtt"
    }
  };type=application/json' -F file=@37C3_\ Feierliche\ Eröffnung.vtt \
  https://publishing.c3voc.de/api/37c3/events/fddf9aa7-4952-497e-b706-2e802deef3cc/file
```

or with a static token:

```sh
curl -i -X PUT -H "Authorization: Token token=34170cc4-0a3d-11e6-823b-6c400891b752" -F 'meta={
    "recording":{
      "language":"deu",
      "mime_type": "text/vtt"
    }
  };type=application/json' -F file=@37C3_\ Feierliche\ Eröffnung.vtt \
  https://publishing.c3voc.de/api/37c3/events/fddf9aa7-4952-497e-b706-2e802deef3cc/file
```

## Development

Use Python 3.12+ and install all dependencies, including ruff and pyright:

```sh
poetry env use python3.12
poetry install
cp publishing_gw/config.py{.template,}
```

Start the server with debug logging, by default on <http://[::1]:5005/docs>:

```sh
poetry run dev
```

Settings are read from environment variables:

| Variable           | Default               | Purpose                                       |
| ------------------ | --------------------- | --------------------------------------------- |
| `PORT`             | `5005`                | port to listen on, always on `::1`            |
| `VOCTOWEB_API_KEY` | empty                 | needed to register uploaded files in voctoweb |
| `SFTP_UPLOAD_HOST` | `upload.media.ccc.de` | CDN host, accessed with your SSH key          |
| `SFTP_UPLOAD_USER` | `cdn-app`             | user on the CDN host                          |

For the SSO settings see [SSO](docs/SSO.md).

**A local gateway works on production data by default:** uploads go to the production CDN and
voctoweb. To use another voctoweb instance, change `VOCTOWEB_URL` in `publishing_gw/voctoweb.py`.

To run ruff on changed files before each commit, install [pre-commit](https://pre-commit.com) and
enable the hook once per clone:

```sh
pre-commit install
```

Check all code:

```sh
poetry run ruff check publishing_gw
poetry run pyright publishing_gw
```

To try subtitle uploads against the local gateway, leave out `--upload` for a dry run:

```sh
GATEWAY_URL='http://[::1]:5005' scripts/upload_vtt.py eth0_2025 ./subs
```
