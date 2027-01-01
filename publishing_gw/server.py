import logging
import os
import pathlib
import subprocess
import tomllib

import pydantic
import uvicorn
from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Path,
    UploadFile,
)
from fastapi.encoders import jsonable_encoder
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, TypeAdapter
from requests.exceptions import HTTPError, RequestException

from publishing_gw import cdn, voctoweb
from publishing_gw.auth import (
    auth_required,
    get_security_schemes,
    has_write_access,
    init_swagger_ui,
    verify_auth_token,
)
from publishing_gw.model import Conference, DetailedEvent

logger = logging.getLogger(__name__)

def get_version():
    """Version from pyproject.toml plus the current git commit, e.g. 0.3.0+5348f98"""
    root = pathlib.Path(__file__).parent.parent
    with open(root / "pyproject.toml", "rb") as f:
        version = tomllib.load(f)["tool"]["poetry"]["version"]
    try:
        commit = subprocess.run(
            # only the hash, never a tag name; "-dirty" marks uncommitted changes
            ["git", "describe", "--always", "--dirty", "--exclude=*"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("could not read git commit: %s", e)
        return version
    return f"{version}+{commit}"


app = FastAPI(
    title="c3voc Publishing Gateway",
    description="simplify publishing of auxiliary content like slides, subtitles, and other additional metadata to the c3voc infrastructure",
    version=get_version(),
    swagger_ui_parameters={
        "deepLinking": True,
        "persistAuthorization": True,
    },
    swagger_ui_init_oauth=init_swagger_ui()
)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    openapi_schema.setdefault("components", {})["securitySchemes"] = get_security_schemes()

    protected_operations = [
        ("/api/{conference}/events/{guid}", "post"),
        ("/api/{conference}/events/{guid}", "patch"),
        ("/api/recordings", "post"),
        ("/api/{conference}/events/{guid}/file", "put"),
        ("/api/auth/me", "get"),
        ("/api/auth/jwt", "get"),
    ]

    for path, method in protected_operations:
        operation = openapi_schema.get("paths", {}).get(path, {}).get(method)
        if operation is not None:
            operation["security"] = [{"oidc": []}, {"oauth": []}, {"api_key": []}]

    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi


def Error(message=None, status_code=400, detail=None):
    return JSONResponse(
        status_code=status_code,
        content={"errors": [{"message": message or detail or "unknown error"}]},
    )


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/docs", status_code=302)


@app.get(
    "/api/{conference}",
    summary="Get conference/series/project metadata needed for publishing from voctoweb/c3tracker etc.",
)
async def get_conference(
    conference: str = Path(example="37c3"),
) -> Conference:
    def get_page(after: str | None):
        return voctoweb.graphql(
            """query Conference($slug: ID!, $after: String){
            	conference(id: $slug) {
            		id
            		title
            		events:lectures(after: $after) {
                        pageInfo {
                            hasNextPage
                            endCursor
                        }
                        nodes {
                            guid
                            slug
                            title
                            date
                            video: videoPreferred {
                                filename
                            }
                        }
                    }
        	    }
            }""",
            slug=conference,
            after=after,
        )["conference"]

    page = get_page(None)
    if page is None:
        raise HTTPException(status_code=404, detail="Conference not found")
    result = page

    while page["events"]["pageInfo"]["hasNextPage"]:
        page = get_page(page["events"]["pageInfo"]["endCursor"])
        result["events"]["nodes"].extend(page["events"]["nodes"])

    result["events"] = result.get("events", {}).get("nodes", [])
    result["events"] = [event for event in result["events"] if event is not None] # api returns null in some cases at the moment

    return Conference.model_validate(result)


@app.get(
    "/api/{conference}/events/{guid}",
    summary="Get event/lecture/item metadata needed for publishing from voctoweb/schedule etc.",
)
async def get_event(
    conference: str = Path(example="37c3"),
    guid: str = Path(example="b64fa58b-6f1c-45ef-8dd1-c09947f8a455"),
) -> DetailedEvent:
    try:
        res = voctoweb.get(f"/public/events/{guid}", fail=True)
    except HTTPError as e:
        return Error(f'Upstream Error: {e}', status_code=404)
    return TypeAdapter(DetailedEvent).validate_python(res)


@app.post(
    "/api/{conference}/events/{guid}",
    summary="Create or update event metadata, compatible with existing voctoweb private API",
)
async def upsert_event(
    conference: str, guid: str, token: dict = Depends(has_write_access())
):

    # ... (Adapt the request logic for FastAPI)

    return Error(status_code=501, detail="Not implemented yet")


@app.patch(
    "/api/{conference}/events/{guid}",
    summary="Update event metadata, compatible with existing voctoweb private API",
)
async def patch_event(conference: str, guid: str, token: dict = Depends(has_write_access())):
    #
    # ... (Adapt the request logic for FastAPI)
    return Error(status_code=501, detail="Not implemented yet")


@app.post(
    "/api/recordings",
    summary="Create or update recording metadata, compatible with existing voctoweb private API",
    tags=["legacy"],
)
async def recordings(payload: dict = Form(...), token: str = Depends(has_write_access())):
    # ... (Adapt the rest of the recordings function for FastAPI)
    return Error(status_code=501, detail="Not implemented yet")


class FileMeta(BaseModel):
    language: str
    mime_type: str


class FileUpsertBody(BaseModel):
    recording: FileMeta
    # other: any

    class Config:
        arbitrary_types_allowed = True


@app.put(
    "/api/{conference}/events/{guid}/file",
    summary="Add (or update) a file to an event e.g. lecture slides, subtitles etc.",
)
async def create_or_update_file(
    conference: str = Path(examples=["37c3"]),
    guid: str = Path(examples=["b64fa58b-6f1c-45ef-8dd1-c09947f8a455"]),
    file: UploadFile = File(),  # example="b64fa58b-6f1c-45ef-8dd1-c09947f8a455.deu.vtt"),
    meta: str = Body(..., media_type="application/json"),
    token: dict = Depends(has_write_access()),
):
    if not file.filename.endswith(".vtt"):
        raise HTTPException(
            status_code=400, detail="At the moment, only VTT files are supported"
        )

    try:
        model = FileUpsertBody.model_validate_json(json_data=meta)
    except pydantic.ValidationError as e:
        raise HTTPException(detail=jsonable_encoder(e.errors()), status_code=422) from e

    # get legacy_id from voctoweb
    event = voctoweb.get(f"/public/events/{guid}", fail=True)

    # we need to get the confernce_path and the legacy_id from the event
    # "thumbnails_url": "https://static.media.ccc.de/media/congress/2024/66-59022846-b130-581e-a89f-ecf6e7e43940.thumbnails.vtt",
    path_base = pathlib.Path(
        event.get("thumbnails_url")
        .replace("https://static.media.ccc.de/media/", "")
        .replace(".thumbnails.vtt", "")
    )
    filename = f"{path_base.name}-{model.recording.language}.vtt"
    # filename = f"{legacy_id}-{guid}-{model.recording.language}.vtt"

    conference_path = path_base.parent

    # upload file to cdn.media.ccc.de
    cdn.upload_file(
        file,
        f"/static.media.ccc.de/{conference_path}/{filename}",
    )

    # add (or update) file to voctoweb
    try:
        voctoweb.upsert_recording(
            guid,
            {
                "folder": "",
                **model.recording.model_dump(),
                "filename": filename,
                "mime_type": "text/vtt",
                "language": model.recording.language,
                "state": "auto",
            },
        )
    except (voctoweb.VoctowebError, RequestException) as e:
        logger.error("could not register %s for event %s: %s", filename, guid, e)
        raise HTTPException(
            status_code=502,
            detail=f"File was uploaded to the CDN, but could not be registered in voctoweb: {e}",
        ) from e

    return {"message": "File and data processed"}

@app.get("/api/auth/me", tags=["auth"])
async def me(claims: dict = Depends(auth_required)):
    return {"message": "Authenticated", "claims": claims}


@app.get("/api/auth/jwt", tags=["auth"])
async def jwt(bearer: HTTPAuthorizationCredentials | None = Depends(auth_required)):
    if bearer is not None:
        token = bearer.credentials
        claims = verify_auth_token(token)
        return {"message": "Authenticated", "claims": claims}
    raise HTTPException(status_code=401, detail="Bearer token required")

def dev():
    try:
        run(reload=True, log_level="debug")
    except KeyboardInterrupt:
        pass


def setup_logging(config):
    import logging
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        stream=sys.stdout,
    )
    # config.logger.level = Logger.const_get(ENV['LOG_LEVEL'] ? ENV['LOG_LEVEL'].upcase : 'INFO')
    # config.log_level = (ENV['LOG_LEVEL'] ? ENV['LOG_LEVEL'].downcase : 'info').to_sym


def run(reload=False, log_level="info"):
    port = int(os.environ.get("PORT", 5005))
    config = uvicorn.Config(
        app,
        host="::1",
        port=port,
        log_level=log_level,
        reload=reload,
    )
    setup_logging(config)
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    run()
