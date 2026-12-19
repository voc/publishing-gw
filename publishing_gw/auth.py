import os
import time
import json
from typing import Any, Optional
import logging

import jwt
from jwt import PyJWK
import requests
from fastapi import Depends, HTTPException, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OpenIdConnect

from publishing_gw.config import config


_JWKS_CACHE: dict[str, Any] = {"expires_at": 0, "keys": {}}
_OIDC_CACHE: dict[str, Any] = {"expires_at": 0, "config": None}

def config_value(name: str, env_name: str, default=None) -> Optional[str]:
    return os.environ.get(env_name) or getattr(config, name, default)

def init_swagger_ui() -> dict[str, Any]:
    config_url = auth_config_url()
    if not config_url:
        return {}

    return {
        "clientId": config_value("client_id", "CLIENT_ID", "publishing-gw"),
        "usePkceWithAuthorizationCodeGrant": True,
        "scopes": "openid publishing",
        "additionalQueryStringParams": {
            "nonce": "random_nonce_value"
        },            
    }

def get_security_schemes() -> dict[str, Any]:
    url = auth_config_url()
    url_base = url.replace('/.well-known/openid-configuration', '')
    
    return {
        "oidc": {
            "type": "openIdConnect",
            "openIdConnectUrl": url,
        },
        "api_key": {
            "type": "apiKey",
            "in": "header",
            "name": "Authorization",
            "description": "Legacy API key (Token token=<key>)",
        },
    }
    '''
        "oauth": {
            "type": "oauth2",
            "x-tokenName": "id_token", # todo remove, no longer exist
            "additionalQueryStringParams": {
                "nonce": "random_nonce_value"
            },
            "flows": {
                "implicit": {
                    "authorizationUrl": f"{url_base}../authorize/",
                    "tokenUrl": f"{url_base}../token/",
                    "usePkceWithAuthorizationCodeGrant": True,
                    "scopes": { 
                        "openid": "OpenID Connect scope", 
                        "publishing": "Access to publishing API" 
                    },
                },
            },
        },
    '''
    


logger = logging.getLogger(__name__)

security = HTTPBearer(auto_error=False)

async def auth_required(
    authorization: Optional[str] = Header(None),
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security),
    groups: Optional[list[str]] = None
):
    api_key = None

    if auth is not None:
        token = auth.credentials
        claims = verify_auth_token(token)
        if "groups" not in claims or not isinstance(claims["groups"], list):
            if not any(group in config.allowed_groups for group in claims["groups"]) and \
               not any(group in groups for group in claims["groups"]):
            
                raise HTTPException(status_code=403, detail="The provided JWT does not contain required group membership, did you forget to add scope `publishing`?")
        return claims


    api_key = authorization or ''
    if api_key.startswith("Token "):
        api_key = api_key.split(" ")[1]
    if api_key.startswith("token="):
        api_key = api_key.split("=")[1]

    if not api_key:
        raise HTTPException(status_code=400, detail="Please provide an API key")
    if api_key not in config.allowed_keys:
        raise HTTPException(status_code=403, detail="The provided API key is not valid")
    return { 
        "secheme": auth.scheme if auth else "api_key",
        "groups": ["publishing"],
        "api_key": api_key
    }


def _has_conference_write_access(conference: Optional[str], claims: dict[str, Any]) -> bool:
    groups = claims.get("groups")
    if not isinstance(groups, list):
        return False

    if any(group in config.allowed_groups for group in groups):
        return True

    if conference and f"publishing_{conference}" in groups:
        return True

    # Group prefixes like publishing_eth grant access to eth0, eth1, ...
    if conference:
        for group in groups:
            if group.startswith("publishing_"):
                prefix = group[len("publishing_"):]
                if conference.startswith(prefix):
                    return True

    return False


def has_write_access(conference: Optional[str] = None):
    fixed_conference = conference

    def dependency(
        claims: dict[str, Any] = Depends(auth_required),
        conference: Optional[str] = None,
    ) -> dict[str, Any]:
        effective_conference = fixed_conference or conference
        if not _has_conference_write_access(effective_conference, claims):
            raise HTTPException(status_code=403, detail="No write access for this conference")
        return claims

    return dependency

class SSO(OpenIdConnect):
    def __init__(self, auto_error: bool = True):
        super().__init__(
            openIdConnectUrl=auth_config_url(),
            auto_error=auto_error,
        )




def auth_config_url() -> Optional[str]:
    explicit = config_value("oauth_config_url", "OAUTH_CONFIG_URL")
    if explicit:
        return explicit

    issuer = config_value("oidc_issuer", "OIDC_ISSUER")
    if issuer:
        return f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    return None


def get_oidc_configuration(required: bool = False) -> Optional[dict[str, Any]]:
    config_url = auth_config_url()
    if not config_url:
        if required:
            raise HTTPException(
                status_code=401,
                detail="auth token authentication is not configured",
            )
        return None

    if _OIDC_CACHE["config"] and _OIDC_CACHE["expires_at"] > time.time():
        return _OIDC_CACHE["config"]

    ttl = int(config_value("oidc_cache_ttl_seconds", "OIDC_CACHE_TTL_SECONDS") or 300)

    try:
        response = requests.get(config_url, timeout=5)
        response.raise_for_status()
        oidc_config = response.json()
    except requests.RequestException as e:
        if required:
            raise HTTPException(status_code=503, detail="Unable to fetch OIDC discovery") from e
        return None

    _OIDC_CACHE["config"] = oidc_config
    _OIDC_CACHE["expires_at"] = time.time() + ttl
    return oidc_config


def _oidc_settings() -> dict[str, Any]:
    oidc_config = get_oidc_configuration(required=False) or {}

    return {
        "issuer": config_value("oidc_issuer", "OIDC_ISSUER") or oidc_config.get("issuer"),
        "audience": config_value("oidc_audience", "OIDC_AUDIENCE"),
        "jwks_url": config_value("oidc_jwks_url", "OIDC_JWKS_URL") or oidc_config.get("jwks_uri"),
        "algorithms": getattr(config, "oidc_algorithms", ["RS256"]),
        "jwks_ttl_seconds": int(config_value("oidc_jwks_ttl_seconds", "OIDC_JWKS_TTL_SECONDS") or 300),
    }


def _fetch_jwks(settings: dict[str, Any]) -> dict[str, Any]:
    jwks_url = settings["jwks_url"]
    if not jwks_url:
        raise HTTPException(
            status_code=401,
            detail="auth token authentication is not configured",
        )

    if _JWKS_CACHE["keys"] and _JWKS_CACHE["expires_at"] > time.time():
        return _JWKS_CACHE["keys"]

    try:
        response = requests.get(jwks_url, timeout=5)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as e:
        raise HTTPException(status_code=503, detail="Unable to fetch JWKS") from e

    keys: dict[str, Any] = {}
    for jwk in payload.get("keys", []):
        kid = jwk.get("kid")
        if not kid:
            continue
        try:
            keys[kid] = PyJWK(jwk).key
        except Exception:
            continue

    if not keys:
        raise HTTPException(status_code=503, detail="No JWKS keys available")

    _JWKS_CACHE["keys"] = keys
    _JWKS_CACHE["expires_at"] = time.time() + settings["jwks_ttl_seconds"]
    return keys


def verify_auth_token(token: str) -> dict[str, Any]:
    settings = _oidc_settings()

    try:
        header = jwt.get_unverified_header(token)
    except jwt.exceptions.InvalidTokenError as e:
        logger.warning("Invalid token header: %s", str(e))
        raise HTTPException(status_code=401, detail="Invalid auth token header") from e

    keys = _fetch_jwks(settings)
    key = keys.get(header.get("kid"))
    if not key:
        raise HTTPException(status_code=401, detail="Unknown token key id")

    try:
        result = jwt.decode(
            token,
            key=key,
            algorithms=[header['alg'], ],
            audience=settings["audience"] or 'publishing-gw',
            issuer=settings["issuer"],
            options={
                "verify_signature": True,
                "verify_aud": bool(settings["audience"]),
            },
        )
    except jwt.exceptions.InvalidTokenError as e:
        logger.warning("Token verification failed: %s", str(e))
        logger.warning(settings)
        raise HTTPException(status_code=401, detail=f"Invalid auth token: {str(e)}") from e

    return result