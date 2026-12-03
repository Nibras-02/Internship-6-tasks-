"""Builds the PDF ticket in memory with ReportLab."""
from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def verification_url(booking):
    return settings.SITE_URL.rstrip("/") + reverse("verify_ticket", args=[booking.verification_token])


def ticket_details(booking):
    """Everything printed on the ticket, as (label, value) pairs."""
    show = booking.show
    movie = show.movie
    theater = show.screen.theater
    return [
        ("Movie", movie.title),
        ("Language", movie.language.name),
        ("Genre", ", ".join(g.name for g in movie.genres.all())),
        ("Theater", f"{theater.name}, {theater.city.name}"),
        ("Screen", show.screen.name),
        ("Show timing", timezone.localtime(show.start_time).strftime("%a %d %b %Y, %I:%M %p")),
        ("Seats", ", ".join(seat.label for seat in booking.seats.all())),
        ("Booking ID", booking.reference),
        ("Payment reference", booking.payment_reference),
        ("Amount", f"Rs. {show.price * booking.seat_count:.2f}"),
        ("Booked by", booking.user.username),
    ]


def qr_drawing(text, size):
    widget = QrCodeWidget(text)
    left, bottom, right, top = widget.getBounds()
    drawing = Drawing(size, size, transform=[size / (right - left), 0, 0, size / (top - bottom), 0, 0])
    drawing.add(widget)
    drawing.hAlign = "CENTER"
    return drawing


def build_ticket_pdf(booking):
    styles = getSampleStyleSheet()
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A5, title=f"Ticket {booking.reference}",
        leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
    )
    rows = [
        [Paragraph(f"<b>{label}</b>", styles["Normal"]), Paragraph(escape(value), styles["Normal"])]
        for label, value in ticket_details(booking)
    ]
    table = Table(rows, colWidths=[38 * mm, 86 * mm])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
        ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    centered = styles["Normal"].clone("centered", alignment=1)
    document.build([
        Paragraph("Movie Ticket", styles["Title"]),
        table,
        Spacer(1, 6 * mm),
        qr_drawing(verification_url(booking), 45 * mm),
        Paragraph("Scan to verify this ticket", centered),
    ])
    return buffer.getvalue()
