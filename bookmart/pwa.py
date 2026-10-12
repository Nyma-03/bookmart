"""Installable-app support: a manifest per company, icons made from the company logo, a service worker."""
import io
import json

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.views.decorators.cache import cache_control

from accounts.models import Company

THEME = "#12302f"


def manifest(request):
    company = getattr(request, "company", None)
    name = company.name if company else settings.PLATFORM_NAME
    cid = company.pk if company else 0
    data = {
        "name": name, "short_name": name[:12], "description": company.tagline if company else "",
        "start_url": "/", "scope": "/", "display": "standalone", "orientation": "any",
        "background_color": "#f2f4f3", "theme_color": THEME,
        "icons": [
            {"src": f"/pwa/icon/{cid}/192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": f"/pwa/icon/{cid}/512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": f"/pwa/icon/{cid}/512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return JsonResponse(data, content_type="application/manifest+json")


@cache_control(max_age=3600)
def icon(request, company_id, size):
    """Square app icon: the company's logo on a white tile, or its initials on a green tile."""
    from PIL import Image, ImageDraw, ImageFont
    if size not in (192, 512):
        raise Http404
    company = Company.objects.filter(pk=company_id).first() if company_id else None
    tile = Image.new("RGBA", (size, size), "white")
    drawn = False
    if company and company.logo:
        try:
            with Image.open(company.logo.path) as logo:
                logo = logo.convert("RGBA")
                logo.thumbnail((int(size * 0.7), int(size * 0.7)))
                tile.paste(logo, ((size - logo.width) // 2, (size - logo.height) // 2), logo)
                drawn = True
        except (OSError, ValueError):
            pass
    if not drawn:
        tile = Image.new("RGBA", (size, size), THEME)
        d = ImageDraw.Draw(tile)
        words = ((company.name if company else settings.PLATFORM_NAME).split() or ["?"])
        text = "".join(w[0] for w in words[:2]).upper()
        try:
            font = ImageFont.load_default(size=int(size * 0.45))
        except TypeError:
            font = ImageFont.load_default()
        box = d.textbbox((0, 0), text, font=font)
        d.text(((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]), text, fill="white", font=font)
    buf = io.BytesIO()
    tile.convert("RGB").save(buf, "PNG")
    return HttpResponse(buf.getvalue(), content_type="image/png")


def service_worker(request):
    """Caches only public files (CSS, JS, the offline page). Private pages are never stored on the device."""
    js = render(request, "pwa/sw.js", {"static_css": static("css/app.css"), "static_js": static("js/billing.js")}).content
    resp = HttpResponse(js, content_type="application/javascript")
    resp["Service-Worker-Allowed"] = "/"
    resp["Cache-Control"] = "no-cache"
    return resp


def offline(request):
    return render(request, "pwa/offline.html")
