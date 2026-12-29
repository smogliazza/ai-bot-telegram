from django.http import FileResponse, HttpRequest, HttpResponseNotModified
from django.http.response import HttpResponseBase

from invoices.models import Invoice


def invoice_file_response(request: HttpRequest, invoice: Invoice) -> HttpResponseBase:
    """Stream the original file. Callers must have checked access already."""
    etag = f'"{invoice.image_sha256}"'
    if request.headers.get("If-None-Match") == etag:
        return HttpResponseNotModified()
    response = FileResponse(
        invoice.image.open("rb"),
        content_type=invoice.content_type,
        filename=f"factura-{invoice.pk}",
    )
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    response["X-Frame-Options"] = "SAMEORIGIN"  # the admin embeds PDFs
    return response
