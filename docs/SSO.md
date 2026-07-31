# Auth

## Usage

Requests can use:

    Authorization: Bearer <access-token>

or: 

    Authorization: Token <static-token>


## Bearer token

Bearer tokens can be validated against an OIDC JWKS endpoint, e.g. Authentik at https://sso.c3voc.de

### Configuration

Configure either in `publishing_gw/config.py`:

    oidc_issuer = "https://sso.c3voc.de/"
    oidc_audience = "publishing-gw"
    oidc_jwks_url = "https://sso.c3voc.de/application/o/publishing-gw/jwks/"

or with environment variables:

    OIDC_ISSUER=https://sso.c3voc.de/
    OIDC_AUDIENCE=publishing-gw
    OIDC_JWKS_URL=https://sso.c3voc.de/application/o/publishing-gw/jwks/

