# Publishing Gateway

To run install poetry and execute:

    cp publishing_gw/config.py{.template,}
    
    poetry run publishing-gw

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
