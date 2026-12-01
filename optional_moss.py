"""MOSS prompt generation and layout overlay for C-UMI."""

from aiohttp import web
from server import PromptServer

from .moss_layout import UmiMossLayoutStudio, compile_layout, import_layout
from .moss_prompt import UmiMossPromptGenerator, UmiMossTextEncode


@PromptServer.instance.routes.post("/umiapp/moss-layout/compile")
async def compile_moss_layout(request):
    """The model prompt and plain-text prompt for the editor's draft."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"success": False, "error": "Malformed request body."}, status=400)
    prompt, plain, width, height = compile_layout(data.get("layout"))
    return web.json_response({"success": True, "prompt": prompt, "text_prompt": plain, "width": width, "height": height})


@PromptServer.instance.routes.post("/umiapp/moss-layout/import")
async def import_moss_layout(request):
    """A draft from pasted layout JSON."""
    try:
        data = await request.json()
        layout = import_layout(data.get("text"), data.get("width") or 0, data.get("height") or 0)
    except ValueError as exc:
        return web.json_response({"success": False, "error": str(exc)}, status=400)
    except Exception:
        return web.json_response({"success": False, "error": "Malformed request body."}, status=400)
    return web.json_response({"success": True, "layout": layout})


NODE_CLASS_MAPPINGS = {
    "UmiMossPromptGenerator": UmiMossPromptGenerator,
    "UmiMossTextEncode": UmiMossTextEncode,
    "UmiMossLayoutStudio": UmiMossLayoutStudio,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "UmiMossPromptGenerator": "Umi MOSS Prompt Generator",
    "UmiMossTextEncode": "Umi MOSS Encode + Token Budget",
    "UmiMossLayoutStudio": "Umi MOSS Layout Studio",
}
