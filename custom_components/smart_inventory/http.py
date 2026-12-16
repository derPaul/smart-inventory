"""HTTP views for uploading and downloading manual files (PDFs, images…)."""

from __future__ import annotations

from http import HTTPStatus
import mimetypes

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, callback

from .const import API_URL
from .db import InventoryError, ItemNotFound
from .manager import get_manager

MAX_UPLOAD_BYTES = 15 * 1024 * 1024


class ManualUploadView(HomeAssistantView):
    """Accept a multipart upload: fields item_id, title (optional) and file."""

    url = f"{API_URL}/manuals/upload"
    name = "api:smart_inventory:manual_upload"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        data = await request.post()
        item_id = data.get("item_id")
        upload = data.get("file")
        if not isinstance(item_id, str) or not isinstance(upload, web.FileField):
            return self.json_message("item_id and file are required", HTTPStatus.BAD_REQUEST)
        content = await hass.async_add_executor_job(upload.file.read)
        if len(content) > MAX_UPLOAD_BYTES:
            return self.json_message("file too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        title = data.get("title") if isinstance(data.get("title"), str) else ""
        try:
            manual = await get_manager(hass).async_add_manual_file(
                item_id,
                title,
                upload.filename or "file",
                content,
                upload.content_type,
            )
        except ItemNotFound:
            return self.json_message("item not found", HTTPStatus.NOT_FOUND)
        except InventoryError as err:
            return self.json_message(str(err), HTTPStatus.BAD_REQUEST)
        return self.json(manual)


class ManualDownloadView(HomeAssistantView):
    """Serve a stored manual. Use a signed path (auth/sign_path) for links."""

    url = API_URL + "/manuals/{manual_id}"
    name = "api:smart_inventory:manual"
    requires_auth = True

    async def get(self, request: web.Request, manual_id: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        manager = get_manager(hass)
        try:
            manual = await manager.async_get_manual(manual_id)
        except ItemNotFound:
            return self.json_message("not found", HTTPStatus.NOT_FOUND)
        if not manual.get("filename"):
            raise web.HTTPFound(manual["url"])
        path = manager.manual_file_path(manual["filename"])
        content_type = (
            manual.get("content_type")
            or mimetypes.guess_type(path.name)[0]
            or "application/octet-stream"
        )
        return web.FileResponse(path, headers={"Content-Type": content_type})


@callback
def async_register_views(hass: HomeAssistant) -> None:
    hass.http.register_view(ManualUploadView())
    hass.http.register_view(ManualDownloadView())
